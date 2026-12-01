import asyncio
from datetime import datetime
import io
import os
import re
import unicodedata
import aiohttp
from playwright.async_api import async_playwright
from pypdf import PdfReader


def normalizar(txt):
  if not txt:
    return ""
  txt = "".join(
      c
      for c in unicodedata.normalize("NFD", str(txt))
      if unicodedata.category(c) != "Mn"
  )
  return re.sub(r"\s+", " ", txt.upper()).strip()


# URL do Webhook do Google Apps Script
URL_PLANILHA = (
    os.environ.get("URL_GOOGLE_PLANILHA")
    or os.environ.get("WEBHOOK_DOCS_URL")
    or ""
)

# 🎯 TESTE DE FOGO COM A INSTITUIÇÃO 96 (PELEGRINO CIPRIANI)
codigos = [96]

print(f"📖 {len(codigos)} instituições na fila de extração.\n")


# ==============================================================================
# IDENTIFICADOR ROBUSTO DAS MODALIDADES TÉCNICAS DO SIPE
# ==============================================================================
def identificar_modalidade(ato_bruto):
  norm_sem_espaco = re.sub(r"[^A-Z0-9]", "", normalizar(ato_bruto))

  # Rejeita polos, credenciamento geral, mudança de endereço/denominação
  if any(
      p in norm_sem_espaco
      for p in ["POLO", "MUDANCA", "CREDENCIAMENTO", "NOVAAUTORIZACAO"]
  ):
    return None

  # 1. Autorização de Curso (Ato Antigo / Geral de Curso Técnico)
  if "AUTORIZACAODECURSO" in norm_sem_espaco or norm_sem_espaco.endswith(
      "AUTORIZACAOCURSO"
  ):
    return "AUTORIZAÇÃO DE CURSO"

  # 2. Especialização Técnica
  if "ESPECIALIZA" in norm_sem_espaco:
    if "EAD" in norm_sem_espaco:
      return "ESPECIALIZAÇÃO TÉCNICA DE NIVEL MÉDIO EAD"
    return "ESPECIALIZAÇÃO DE EDUCAÇÃO PROFISSIONAL NIVEL MÉDIO"

  # 3. Turmas Especiais
  if "TURMASESPECIAIS" in norm_sem_espaco or "TURMAESPECIAL" in norm_sem_espaco:
    if "CONVALIDACAO" in norm_sem_espaco:
      return "AUTORIZAÇÃO PARA TURMAS ESPECIAIS CONVALIDAÇÃO DE ESTUDOS"
    return "AUTORIZAÇÃO PARA TURMAS ESPECIAIS"

  # 4. Fora de Sede
  if "FORADESEDE" in norm_sem_espaco or "FORADSEDE" in norm_sem_espaco:
    if "CONVALIDACAO" in norm_sem_espaco:
      return (
          "AUTORIZAÇÃO DA EDUCAÇÃO PROFISSIONAL TECNICA DE NIVEL MÉDIO FORA DE"
          " SEDE CONVALIDAÇÃO DE ESTUDOS"
      )
    if "ARTICULADO" in norm_sem_espaco:
      return (
          "AUTORIZAÇÃO CURSO FORA DE SEDE ARTICULADO CONCOMITANTE E SUBSEQUENTE"
      )
    return (
        "AUTORIZAÇÃO DA EDUCAÇÃO PROFISSIONAL TECNICA DE NIVEL MÉDIO FORA DE"
        " SEDE"
    )

  # 5. Articulado / Concomitante / Subsequente / Integrado (cobre textos com 'SUBSEQUE')
  if any(
      k in norm_sem_espaco
      for k in ["CONCOMITANTE", "SUBSEQ", "INTEGRADO", "ARTICULADO"]
  ):
    is_ead = "EAD" in norm_sem_espaco
    is_articulado = "ARTICULADO" in norm_sem_espaco
    is_convalida = "CONVALIDA" in norm_sem_espaco

    if is_ead:
      if is_articulado:
        return (
            "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE"
            " EM EAD"
        )
      return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE EM EAD"

    if is_convalida:
      if "INTEGRADO" in norm_sem_espaco:
        return (
            "AUTORIZAÇÃO ED. PROFISSIONAL ENSINO MEDIO INTEGRADO CONVALIDAÇÃO"
            " DE ESTUDOS"
        )
      return (
          "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE"
          " CONVALIDAÇÃO DE ESTUDOS"
      )

    if is_articulado:
      return "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE"
    if "CONCOMITANTE" in norm_sem_espaco and "SUBSEQ" in norm_sem_espaco:
      return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE"
    if "SUBSEQ" in norm_sem_espaco:
      return "AUTORIZAÇÃO ED.PROFISSIONAL SUBSEQUENTE"
    if "CONCOMITANTE" in norm_sem_espaco:
      return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE"

  # Se for autorização com perfil profissional técnico
  if "AUTORIZACAO" in norm_sem_espaco and "PROFISSIONAL" in norm_sem_espaco:
    return ato_bruto.strip()

  return None


# ==============================================================================
# PARSER DAS 11 COLUNAS DA ABA ATOS
# ==============================================================================
def extrair_dados_do_pdf(conteudo_pdf_bytes, cod):
  try:
    reader = PdfReader(io.BytesIO(conteudo_pdf_bytes))
    paginas = [p.extract_text() or "" for p in reader.pages]
    texto_completo = "\n".join(paginas)
  except Exception as e:
    print(f"  ❌ Erro ao ler PDF: {e}")
    return []

  nome_instituicao = f"Instituição Cód. {cod}"
  municipio_sede = "CUIABÁ"

  m_inst = re.search(
      r"Institui[çc][ãa]o\s*:\s*([^\n\r]+)", texto_completo, re.IGNORECASE
  )
  if m_inst:
    cand = m_inst.group(1).strip()
    cand = re.split(
        r"Munic[íi]pio|Mantenedora|CNPJ", cand, flags=re.IGNORECASE
    ).strip()
    if len(cand) > 3:
      nome_instituicao = cand

  m_mun = re.search(
      r"Munic[íi]pio\s*:\s*([^\n\r]+)", texto_completo[:1000], re.IGNORECASE
  )
  if m_mun:
    cand_m = m_mun.group(1).strip()
    cand_m = re.split(r"CNPJ|Tipo|Data", cand_m, flags=re.IGNORECASE).strip()
    if cand_m:
      municipio_sede = cand_m.upper()

  blocos = re.split(r"\n(?=(?:####\s*)?(?:Ato\b|Ato Antigo\b))", texto_completo)
  linhas_extraidas = []

  for bloco in blocos:
    m_ato = re.search(
        r"Ato Regulatório\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE
    )
    if not m_ato:
      continue

    ato_bruto = re.split(
        r"Situa[çc][ãa]o", m_ato.group(1).strip(), flags=re.IGNORECASE
    ).strip()
    modalidade_oficial = identificar_modalidade(ato_bruto)
    if not modalidade_oficial:
      continue

    # Situação
    m_sit = re.search(r"Situa[çc][ãa]o\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE)
    situacao = "REGULAR"
    if m_sit:
      sit_txt = m_sit.group(1).strip().upper()
      if "VENCIDO" in sit_txt:
        situacao = "VENCIDO"
      elif "AUTORIZADO" in sit_txt or "REGULAR" in sit_txt:
        situacao = "REGULAR"

    # Modelo de Documento
    m_mod = re.search(
        r"(?:Modelo|Tipo)\s*de\s*Documento\s*:\s*([^\n\r]+)",
        bloco,
        re.IGNORECASE,
    )
    modelo_doc = "ATO DE AUTORIZAÇÃO DE CURSO"
    if m_mod:
      cand_mod = m_mod.group(1).strip()
      cand_mod = re.split(
          r"Munic[íi]pio|Data|Nº", cand_mod, flags=re.IGNORECASE
      ).strip()
      if cand_mod:
        modelo_doc = cand_mod

    # Município do Curso
    m_mc = re.search(
        r"Munic[íi]pio do Curso\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE
    )
    municipio_curso = municipio_sede
    if m_mc:
      cand_mc = m_mc.group(1).strip()
      cand_mc = re.split(
          r"Data|Nº|Validade", cand_mc, flags=re.IGNORECASE
      ).strip()
      if len(cand_mc) > 2:
        municipio_curso = cand_mc.upper()

    # Nº Documento
    m_num = re.search(
        r"N[º°\.]?\s*Documento\s*:\s*([0-9\/\-\.A-Za-z]+)", bloco, re.IGNORECASE
    )
    num_doc = m_num.group(1).strip() if m_num else "S/N"

    # Data de Publicação
    m_pub = re.search(
        r"Data de Publica[çc][ãa]o\s*:\s*(\d{2}/\d{2}/\d{4})",
        bloco,
        re.IGNORECASE,
    )
    data_pub = m_pub.group(1).strip() if m_pub else ""

    # Validade
    m_val = re.search(
        r"Validade\s*:\s*(\d{2}/\d{2}/\d{4})\s*(?:[àaA-Z\s]+)?\s*(\d{2}/\d{2}/\d{4})?",
        bloco,
        re.IGNORECASE,
    )
    validade = "Não especificada"
    dt_fim_ref = datetime(1900, 1, 1)

    if m_val:
      d_ini = m_val.group(1)
      d_fim = m_val.group(2)
      if d_ini and d_fim:
        validade = f"{d_ini} a {d_fim}"
        try:
          dt_fim_ref = datetime.strptime(d_fim, "%d/%m/%Y")
        except Exception:
          pass
      elif d_ini:
        validade = f"Até {d_ini}"
        try:
          dt_fim_ref = datetime.strptime(d_ini, "%d/%m/%Y")
        except Exception:
          pass

    # Página da Publicação
    m_pag = re.search(
        r"P[áa]gina da Publica[çc][ãa]o\s*:\s*([0-9\/\-\sE]+)",
        bloco,
        re.IGNORECASE,
    )
    pag_pub = m_pag.group(1).strip() if m_pag else ""

    # Extração dos Cursos Técnicos
    cursos_encontrados = []
    for linha in bloco.splitlines():
      l_norm = normalizar(linha)
      if "TECNICO" in l_norm or "ESPECIALIZA" in l_norm:
        cand_curso = re.sub(r"^[>\s]+", "", linha.strip())
        # Filtra cabeçalhos genéricos
        if (
            "TECNICO" in normalizar(cand_curso)
            or "ESPECIALIZACAO" in normalizar(cand_curso)
        ):
          cursos_encontrados.append(cand_curso)

    cursos_encontrados = list(dict.fromkeys(cursos_encontrados))
    if not cursos_encontrados:
      continue

    for c_final in cursos_encontrados:
      linhas_extraidas.append({
          "Codigo_Instituicao": cod,
          "Nome_Instituicao": nome_instituicao,
          "Municipio_Curso": municipio_curso,
          "Curso": c_final,
          "Ato_Regulatorio": modalidade_oficial,
          "Situacao": situacao,
          "Modelo_Documento": modelo_doc,
          "Numero_Documento": num_doc,
          "Validade": validade,
          "Data_Publicacao": data_pub,
          "Pagina_Publicacao": pag_pub,
          "_dt_fim": dt_fim_ref,
      })

  # Mantém o ato mais recente por par (Município + Curso)
  consolidados = {}
  for item in linhas_extraidas:
    chave = f"{normalizar(item['Municipio_Curso'])}_{normalizar(item['Curso'])}"
    if chave not in consolidados:
      consolidados[chave] = item
    else:
      if item["_dt_fim"] > consolidados[chave]["_dt_fim"]:
        consolidados[chave] = item

  saida = list(consolidados.values())
  for s in saida:
    s.pop("_dt_fim", None)

  return saida


# ==============================================================================
# NAVEGAÇÃO E ACIONAMENTO NO GENEXUS
# ==============================================================================
async def processar_escola(context, cod, session_http):
  url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
  print(f"[1/1] Consultando cód. {cod}...")

  page = await context.new_page()

  try:
    await page.goto(url, timeout=35000)
    await page.wait_for_load_state("domcontentloaded")

    btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
    await btn_atos.wait_for(state="attached", timeout=12000)

    print("  👉 Abrindo aba de Atos da instituição...")
    await page.evaluate("""() => {
            const b = document.querySelector("input[name='BTATOSDAINSTITUICAO']");
            if (b) { b.click(); }
        }""")
    await asyncio.sleep(1.5)

    btn_pdf = page.locator("input[name*='BTNIMPRIMIR'], input[value*='IMPRIMIR']")
    await btn_pdf.wait_for(state="attached", timeout=15000)

    print("  📄 Acionando IMPRIMIR PDF e capturando relatório...")
    conteudo_pdf_bytes = None

    try:
      async with page.expect_download(timeout=15000) as download_info:
        await page.evaluate("""() => {
                    if (typeof gx !== 'undefined' && gx.evt) {
                        try { gx.evt.setGridEvt(72, null); } catch(e){}
                        gx.evt.execEvt("W0056E'IMPRIMIRPDF'.", this);
                    } else {
                        const btn = document.querySelector("input[name*='BTNIMPRIMIR']");
                        if (btn) btn.click();
                    }
                }""")
      download = await download_info.value
      caminho_temp = await download.path()
      if caminho_temp and os.path.exists(caminho_temp):
        with open(caminho_temp, "rb") as f:
          conteudo_pdf_bytes = f.read()
        os.remove(caminho_temp)
    except Exception as e_dl:
      for p in context.pages:
        if p != page and (
            "pdf" in p.url.lower() or "report" in p.url.lower() or ".aspx" in p.url
        ):
          resp_pdf = await p.request.get(p.url)
          conteudo_pdf_bytes = await resp_pdf.body()
          await p.close()
          break

    await page.close()

    if (
        conteudo_pdf_bytes
        and len(conteudo_pdf_bytes) > 500
        and conteudo_pdf_bytes.startswith(b"%PDF")
    ):
      print(f"  ✅ PDF capturado ({len(conteudo_pdf_bytes)} bytes)!")
      atos = extrair_dados_do_pdf(conteudo_pdf_bytes, cod)
      print(f"  🔍 Atos técnicos localizados e validados: {len(atos)}")

      if atos:
        cabecalho = [
            "Código da Instituição",
            "Nome da Instituição",
            "Município do Curso",
            "Curso",
            "Ato Regulatório",
            "Situação",
            "Modelo de Documento",
            "Nº Documento",
            "Validade",
            "Data de Publicação",
            "Página da Publicação",
        ]

        linhas_tabela = [cabecalho]
        for a in atos:
          linhas_tabela.append([
              a["Codigo_Instituicao"],
              a["Nome_Instituicao"],
              a["Municipio_Curso"],
              a["Curso"],
              a["Ato_Regulatorio"],
              a["Situacao"],
              a["Modelo_Documento"],
              a["Numero_Documento"],
              a["Validade"],
              a["Data_Publicacao"],
              a["Pagina_Publicacao"],
          ])

        print(f"  📡 Enviando {len(atos)} linha(s) para a Planilha Docs...")
        async with session_http.post(
            URL_PLANILHA,
            json=linhas_tabela,
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
          texto_resp = await resp.text()
          print(
              f"  ⭐ Status do Envio: HTTP {resp.status} - Resposta:"
              f" {texto_resp}"
          )
      else:
        print("  ❌ Nenhum ato validado.")
    else:
      print("  ❌ Falha: Os bytes do PDF não foram recebidos.")

  except Exception as e_geral:
    print(f"  ❌ Falha no processamento: {e_geral}")
    await page.close()


async def main():
  async with async_playwright() as p:
    browser = await p.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
    )
    context = await browser.new_context(accept_downloads=True)

    async with aiohttp.ClientSession() as session_http:
      await processar_escola(context, 96, session_http)

    await browser.close()


if __name__ == "__main__":
  asyncio.run(main())
  print("\n🎉 Teste da instituição 96 finalizado!")
