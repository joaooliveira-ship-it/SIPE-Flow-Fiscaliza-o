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
  return "".join(
      c
      for c in unicodedata.normalize("NFD", str(txt))
      if unicodedata.category(c) != "Mn"
  ).upper().strip()


PALAVRAS_CHAVES_ORIGINAIS = [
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

PALAVRAS_NORM = {
    normalizar(re.sub(r"[^A-Z0-9]", "", normalizar(p))): p
    for p in PALAVRAS_CHAVES_ORIGINAIS
}

URL_PLANILHA = (
    os.environ.get("URL_GOOGLE_PLANILHA")
    or os.environ.get("WEBHOOK_DOCS_URL")
    or ""
)

# 🎯 TESTE DE FOGO COM A INSTITUIÇÃO 96
codigos = [96]

print(f"📖 {len(codigos)} instituições na fila de extração.\n")


def extrair_dados_do_pdf(conteudo_pdf_bytes, cod):
  try:
    reader = PdfReader(io.BytesIO(conteudo_pdf_bytes))
    texto_completo = "\n".join([p.extract_text() or "" for p in reader.pages])
  except Exception as e:
    print(f"  ❌ Erro ao ler PDF com PdfReader: {e}")
    return []

  if not texto_completo.strip():
    print("  ⚠️ PDF vazio ou ilegível.")
    return []

  nome_instituicao = f"Instituição Cód. {cod}"
  municipio_sede = "CUIABÁ"

  m_inst = re.search(
      r"Institui[çc][ãa]o\s*:\s*([^\n\r]+)", texto_completo, re.IGNORECASE
  )
  if m_inst:
    cand_nome = m_inst.group(1).strip()
    cand_nome = re.split(
        r"Munic[íi]pio|Mantenedora|CNPJ", cand_nome, flags=re.IGNORECASE
    )[0].strip()
    if cand_nome and len(cand_nome) > 3:
      nome_instituicao = cand_nome

  m_mun_sede = re.search(
      r"Munic[íi]pio\s*:\s*([^\n\r]+)", texto_completo[:1000], re.IGNORECASE
  )
  if m_mun_sede:
    cand_mun = m_mun_sede.group(1).strip()
    cand_mun = re.split(
        r"CNPJ|Tipo|Data", cand_mun, flags=re.IGNORECASE
    )[0].strip()
    if cand_mun:
      municipio_sede = cand_mun.upper()

  blocos = re.split(r"\n(?=Ato\b|Ato Antigo\b)", texto_completo)
  linhas_extraidas = []

  for bloco in blocos:
    m_ato = re.search(
        r"Ato Regulatório\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE
    )
    if not m_ato:
      continue

    ato_reg_bruto = m_ato.group(1).strip()
    ato_reg_bruto = re.split(
        r"Situa[çc][ãa]o", ato_reg_bruto, flags=re.IGNORECASE
    )[0].strip()

    ato_limpo_comparacao = normalizar(re.sub(r"[^A-Z0-9]", "", ato_reg_bruto))
    ato_oficial_encontrado = None

    for chave_norm, texto_original in PALAVRAS_NORM.items():
      if (
          chave_norm in ato_limpo_comparacao
          or ato_limpo_comparacao in chave_norm
      ):
        ato_oficial_encontrado = texto_original
        break

    if not ato_oficial_encontrado:
      continue

    m_sit = re.search(r"Situa[çc][ãa]o\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE)
    situacao = "REGULAR"
    if m_sit:
      sit_cand = m_sit.group(1).strip().upper()
      if "VENCIDO" in sit_cand:
        situacao = "VENCIDO"
      elif "AUTORIZADO" in sit_cand or "REGULAR" in sit_cand:
        situacao = "REGULAR"

    m_mod = re.search(
        r"Modelo de Documento\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE
    )
    modelo_doc = "ATO DE AUTORIZAÇÃO DE CURSO"
    if m_mod:
      cand_mod = m_mod.group(1).strip()
      cand_mod = re.split(
          r"Munic[íi]pio|Data|Nº", cand_mod, flags=re.IGNORECASE
      )[0].strip()
      if cand_mod:
        modelo_doc = cand_mod

    m_mun_c = re.search(
        r"Munic[íi]pio do Curso\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE
    )
    municipio_curso = municipio_sede
    if m_mun_c:
      cand_mc = m_mun_c.group(1).strip()
      cand_mc = re.split(
          r"Data|Nº|Validade", cand_mc, flags=re.IGNORECASE
      )[0].strip()
      if cand_mc and len(cand_mc) > 2:
        municipio_curso = cand_mc.upper()

    m_num = re.search(
        r"N[º°\.]?\s*Documento\s*:\s*([0-9\/\-\.]+)", bloco, re.IGNORECASE
    )
    num_doc = m_num.group(1).strip() if m_num else "S/N"

    m_pub = re.search(
        r"Data de Publica[çc][ãa]o\s*:\s*(\d{2}/\d{2}/\d{4})",
        bloco,
        re.IGNORECASE,
    )
    data_pub = m_pub.group(1).strip() if m_pub else ""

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

    m_pag = re.search(
        r"P[áa]gina da Publica[çc][ãa]o\s*:\s*([0-9\/\-\s]+)",
        bloco,
        re.IGNORECASE,
    )
    pag_pub = m_pag.group(1).strip() if m_pag else ""

    cursos_encontrados = []
    linhas_bloco = [l.strip() for l in bloco.splitlines() if l.strip()]

    for linha_txt in linhas_bloco:
      l_norm = normalizar(linha_txt)
      if (
          "TECNICO EM" in l_norm
          or "TÉCNICO EM" in l_norm
          or "ESPECIALIZA" in l_norm
      ):
        curso_limpo = re.split(r">", linha_txt)[-1].strip()
        cursos_encontrados.append(curso_limpo)

    cursos_encontrados = list(dict.fromkeys(cursos_encontrados))

    if not cursos_encontrados:
      m_curso_rot = re.search(
          r"Curso\s*:\s*([^\n\r]+)", bloco, flags=re.IGNORECASE
      )
      if m_curso_rot:
        cand_c = m_curso_rot.group(1).strip()
        if (
            "TECNICO" in normalizar(cand_c)
            or "PROFISSIONAL" in normalizar(cand_c)
        ):
          cursos_encontrados.append(re.split(r">", cand_c)[-1].strip())

    if not cursos_encontrados:
      continue

    for curso_final in cursos_encontrados:
      linhas_extraidas.append({
          "Codigo_Instituicao": cod,
          "Nome_Instituicao": nome_instituicao,
          "Municipio_Curso": municipio_curso,
          "Curso": curso_final,
          "Ato_Regulatorio": ato_oficial_encontrado,
          "Situacao": situacao,
          "Modelo_Documento": modelo_doc,
          "Numero_Documento": num_doc,
          "Validade": validade,
          "Data_Publicacao": data_pub,
          "Pagina_Publicacao": pag_pub,
          "_dt_fim": dt_fim_ref,
      })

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
    await page.goto(url, timeout=30000)
    await page.wait_for_load_state("domcontentloaded")

    btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
    await btn_atos.wait_for(state="visible", timeout=10000)

    print("  👉 Abrindo aba de Atos da instituição...")
    await btn_atos.click()
    await asyncio.sleep(1)
    await btn_atos.click()

    seletor_btn_pdf = (
        "input[value='IMPRIMIR PDF'], input[name*='BTNIMPRIMIR'],"
        " input[id*='BTNIMPRIMIR']"
    )
    btn_pdf = page.locator(seletor_btn_pdf)
    await btn_pdf.wait_for(state="visible", timeout=12000)

    print("  📄 Clicando no botão IMPRIMIR PDF e capturando resposta...")
    conteudo_pdf_bytes = None

    # Tenta captura via download tradicional ou interceptação de popup/rede
    try:
      async with page.expect_download(timeout=12000) as download_info:
        await btn_pdf.click()
      download = await download_info.value
      caminho_temp = await download.path()
      if caminho_temp and os.path.exists(caminho_temp):
        with open(caminho_temp, "rb") as f:
          conteudo_pdf_bytes = f.read()
        os.remove(caminho_temp)
    except Exception:
      # Se não veio como download tradicional, dispara via JavaScript direto
      print("  🔄 Tentando disparo de relatório via evento GeneXus...")
      try:
        async with page.expect_download(timeout=10000) as dl_info2:
          await page.evaluate(
              "gx.evt.execEvt(\"W0056E'IMPRIMIRPDF'.\", this);"
          )
        dl2 = await dl_info2.value
        caminho_temp2 = await dl2.path()
        if caminho_temp2 and os.path.exists(caminho_temp2):
          with open(caminho_temp2, "rb") as f:
            conteudo_pdf_bytes = f.read()
          os.remove(caminho_temp2)
      except Exception as e_dl:
        print(f"  ⚠️ Aviso de captura: {e_dl}")

    await page.close()

    if (
        conteudo_pdf_bytes
        and len(conteudo_pdf_bytes) > 500
        and conteudo_pdf_bytes.startswith(b"%PDF")
    ):
      print(f"  ✅ PDF capturado ({len(conteudo_pdf_bytes)} bytes)!")
      atos = extrair_dados_do_pdf(conteudo_pdf_bytes, cod)
      print(f"  🔍 Atos técnicos localizados: {len(atos)}")

      if atos:
        # MONTAGEM DA MATRIZ COMPATÍVEL COM O SEU APPS SCRIPT OFICIAL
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
      print("  ❌ Não foi possível obter os bytes do PDF do SIGEDUCA.")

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
