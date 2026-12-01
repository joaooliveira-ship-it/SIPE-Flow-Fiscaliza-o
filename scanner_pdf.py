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
  return re.sub(r"[^A-Z0-9]", "", txt.upper())


# ==============================================================================
# AS 14 MODALIDADES OFICIAIS (TEXTO COMPLETO PARA A PLANILHA)
# ==============================================================================
MODALIDADES_OFICIAIS = [
    "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE",
    "AUTORIZAÇÃO ED.PROFISSIONAL SUBSEQUENTE",
    "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE",
    "AUTORIZAÇÃO PARA TURMAS ESPECIAIS",
    "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE",
    "AUTORIZAÇÃO DA EDUCAÇÃO PROFISSIONAL TECNICA DE NIVEL MÉDIO FORA DE SEDE",
    "AUTORIZAÇÃO CURSO FORA DE SEDE ARTICULADO CONCOMITANTE E SUBSEQUENTE",
    (
        "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE"
        " CONVALIDAÇÃO DE ESTUDOS"
    ),
    (
        "AUTORIZAÇÃO CURSO FORA DE SEDE ARTICULADO CONCOMITANTE E SUBSEQUENTE"
        " CONVALIDAÇÃO DE ESTUDOS"
    ),
    "AUTORIZAÇÃO PARA TURMAS ESPECIAIS CONVALIDAÇÃO DE ESTUDOS",
    (
        "AUTORIZAÇÃO ED. PROFISSIONAL ENSINO MEDIO INTEGRADO CONVALIDAÇÃO DE"
        " ESTUDOS"
    ),
    "ESPECIALIZAÇÃO TÉCNICA DE NIVEL MÉDIO EAD",
    (
        "AUTORIZAÇÃO DA EDUCAÇÃO PROFISSIONAL TECNICA DE NIVEL MÉDIO FORA DE"
        " SEDE CONVALIDAÇÃO DE ESTUDOS"
    ),
    (
        "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE"
        " EM EAD"
    ),
]

# Gera chaves normalizadas para casamento perfeito
CHAVES_NORM = {normalizar(m): m for m in MODALIDADES_OFICIAIS}

URL_PLANILHA = (
    os.environ.get("URL_GOOGLE_PLANILHA")
    or os.environ.get("WEBHOOK_DOCS_URL")
    or ""
)

codigos =


def identificar_modalidade(ato_bruto):
  ato_limpo = normalizar(ato_bruto)

  # 1. Busca direta por equivalência
  for k_norm, nome_oficial in CHAVES_NORM.items():
    if k_norm in ato_limpo or ato_limpo in k_norm:
      return nome_oficial

  # 2. Tratamento para textos truncados pelo SIPE (ex: SUBSEQUE ao invés de SUBSEQUENTE)
  if "CONCOMITANTE" in ato_limpo and "SUBSEQ" in ato_limpo:
    if "EAD" in ato_limpo:
      if "ARTICULADO" in ato_limpo:
        return (
            "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E"
            " SUBSEQUENTE EM EAD"
        )
      return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE EM EAD"
    if "ARTICULADO" in ato_limpo:
      return "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE"
    return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE"

  if "SUBSEQ" in ato_limpo and "EDPROFISSIONAL" in ato_limpo:
    return "AUTORIZAÇÃO ED.PROFISSIONAL SUBSEQUENTE"

  if "CONCOMITANTE" in ato_limpo and "EDPROFISSIONAL" in ato_limpo:
    return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE"

  if "TURMASESPECIAIS" in ato_limpo or "TURMAESPECIAL" in ato_limpo:
    return "AUTORIZAÇÃO PARA TURMAS ESPECIAIS"

  if "FORADSEDE" in ato_limpo or "FORADESEDE" in ato_limpo:
    return (
        "AUTORIZAÇÃO DA EDUCAÇÃO PROFISSIONAL TECNICA DE NIVEL MÉDIO FORA DE"
        " SEDE"
    )

  if "ESPECIALIZACAO" in ato_limpo and "EAD" in ato_limpo:
    return "ESPECIALIZAÇÃO TÉCNICA DE NIVEL MÉDIO EAD"

  return None


def extrair_dados_do_pdf(conteudo_pdf_bytes, cod):
  try:
    reader = PdfReader(io.BytesIO(conteudo_pdf_bytes))
    paginas_texto = [p.extract_text() or "" for p in reader.pages]
    texto_completo = "\n".join(paginas_texto)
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

  # Divide os blocos por Ato ou Ato Antigo
  blocos = re.split(r"\n(?=Ato\b|Ato Antigo\b)", texto_completo)
  linhas_extraidas = []

  for bloco in blocos:
    m_ato = re.search(
        r"Ato Regulatório\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE
    )
    if not m_ato:
      continue

    ato_bruto = m_ato.group(1).strip()
    ato_bruto = re.split(r"Situa[çc][ãa]o", ato_bruto, flags=re.IGNORECASE)[
        0
    ].strip()

    # Validação do ato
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
        r"Modelo de Documento\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE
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
        r"N[º°\.]?\s*Documento\s*:\s*([0-9\/\-\.]+)", bloco, re.IGNORECASE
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

    # Página
    m_pag = re.search(
        r"P[áa]gina da Publica[çc][ãa]o\s*:\s*([0-9\/\-\s]+)",
        bloco,
        re.IGNORECASE,
    )
    pag_pub = m_pag.group(1).strip() if m_pag else ""

    # Extração dos Cursos Técnicos
    cursos_encontrados = []
    for linha in bloco.splitlines():
      l_limpa = linha.strip()
      l_norm = normalizar(l_limpa)
      if (
          "TECNICOEM" in l_norm
          or "TECNICO" in l_norm
          or "ESPECIALIZACAO" in l_norm
      ):
        # Remove eventuais cabeçalhos de hierarquia (> ENSINO MÉDIO...)
        partes = re.split(r">", l_limpa)
        cand_curso = partes[-1].strip()
        if (
            "TECNICO" in normalizar(cand_curso)
            or "ESPECIALIZACAO" in normalizar(cand_curso)
        ):
          cursos_encontrados.append(cand_curso)

    cursos_encontrados = list(dict.fromkeys(cursos_encontrados))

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

  # Consolidação: mantém o ato mais recente por (Município + Curso)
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
        # Monta a matriz compatível com a aba Atos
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
