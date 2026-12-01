import asyncio
from datetime import datetime
import os
import re
import unicodedata
import aiohttp
import pandas as pd
from playwright.async_api import async_playwright
from pypdf import PdfReader


def normalizar_texto(txt):
  if not txt:
    return ""
  return "".join(
      c
      for c in unicodedata.normalize("NFD", str(txt))
      if unicodedata.category(c) != "Mn"
  ).upper().strip()


# 1. CARREGAMENTO DOS CÓDIGOS DO CEE/MT
arquivos_na_raiz = os.listdir(".")
arquivo_pdf = None
for nome in arquivos_na_raiz:
  nome_norm = normalizar_texto(nome)
  if nome.lower().endswith(".pdf") and (
      "CODIG" in nome_norm or "ESCOL" in nome_norm
  ):
    arquivo_pdf = nome
    break

if not arquivo_pdf:
  pdfs = [f for f in arquivos_na_raiz if f.lower().endswith(".pdf")]
  if pdfs:
    arquivo_pdf = pdfs[0]

if not arquivo_pdf or not os.path.exists(arquivo_pdf):
  raise FileNotFoundError(
      "❌ Arquivo PDF com os códigos das instituições não foi localizado."
  )

print(f"📖 Lendo códigos de: '{arquivo_pdf}'...")
codigos_instituicoes = []

reader = PdfReader(arquivo_pdf)
for pag in reader.pages:
  txt = pag.extract_text() or ""
  for n in re.findall(r"\b\d{1,5}\b", txt):
    num = int(n)
    if 1 <= num <= 99999:
      codigos_instituicoes.append(num)

codigos_instituicoes = list(dict.fromkeys(codigos_instituicoes))
print(f"✅ Total: {len(codigos_instituicoes)} cadastros carregados!\n")

# CORREÇÃO CIRÚRGICA 1: Captura unificada da Secret do GitHub
URL_WEBHOOK_PLANILHA = (
    os.environ.get("URL_GOOGLE_PLANILHA")
    or os.environ.get("WEBHOOK_DOCS_URL")
    or ""
)

PASTA_PDFS = "documentos_pdf_oficiais"
os.makedirs(PASTA_PDFS, exist_ok=True)

PADRAO_CURSO_TECNICO = re.compile(
    r"(?:TECNICO\s+EM|T[EÉ]CNIC[OA]\s+EM|ESPECIALIZA[CÇ][AÃ]O.*T[EÉ]CNIC[OA])",
    re.IGNORECASE,
)

todos_atos_coletados = []
lock = asyncio.Lock()


# 2. COMPARADOR DE VIGÊNCIA (RETÉM O MAIS RECENTE)
def converter_data_fim(texto_validade, texto_pub):
  datas = re.findall(r"\b\d{2}/\d{2}/\d{4}\b", str(texto_validade or ""))
  if datas:
    try:
      return datetime.strptime(datas[-1], "%d/%m/%Y")
    except Exception:
      pass
  datas_pub = re.findall(r"\b\d{2}/\d{2}/\d{4}\b", str(texto_pub or ""))
  if datas_pub:
    try:
      return datetime.strptime(datas_pub[-1], "%d/%m/%Y")
    except Exception:
      pass
  return datetime(1900, 1, 1)


# 3. EXTRAÇÃO DO PDF (MAPEAMENTO EXATO DAS SUAS 11 COLUNAS)
def extrair_atos_do_pdf(caminho_arquivo, cod):
  try:
    with open(caminho_arquivo, "rb") as f:
      if not f.read(5).startswith(b"%PDF"):
        return []
    reader_doc = PdfReader(caminho_arquivo)
    texto_completo = "\n".join(
        [(p.extract_text() or "") for p in reader_doc.pages]
    )
  except Exception:
    return []

  if not texto_completo.strip():
    return []

  linhas = [l.strip() for l in texto_completo.splitlines() if l.strip()]

  # --------------------------------------------------------------------------
  # 1. NOME DA INSTITUIÇÃO (CORREÇÃO DA COLUNA B)
  # --------------------------------------------------------------------------
  nome_escola = f"Instituição Cód. {cod}"
  municipio_escola = "CUIABÁ"

  # Procura especificamente a mantida cadastrada
  for idx, l in enumerate(linhas[:50]):
    l_u = l.upper()
    if (
        "IDENTIFICAÇÃO DA MANTIDA:" in l_u
        or "UNIDADE ESCOLAR:" in l_u
        or "MANTIDA:" in l_u
    ):
      partes = re.split(
          r"IDENTIFICAÇÃO DA MANTIDA:|UNIDADE ESCOLAR:|MANTIDA:",
          l,
          flags=re.IGNORECASE,
      )
      cand = (
          partes[-1].strip()
          if len(partes) > 1 and partes[-1].strip()
          else (linhas[idx + 1] if idx + 1 < len(linhas) else "")
      )
      cand = re.sub(r"^\d+\s*[-–]?\s*", "", cand).strip()
      cand = re.split(r"MUNIC[ÍI]PIO", cand, flags=re.IGNORECASE)[0].strip()

      # Rejeita cabeçalhos de processos
      if (
          cand
          and not cand.isdigit()
          and len(cand) > 3
          and not cand.upper().startswith("ATO DE")
          and not cand.upper().startswith("AUTORIZAÇÃO")
      ):
        nome_escola = cand
        break

  for idx, l in enumerate(linhas[:50]):
    l_u = l.upper()
    if "MUNICÍPIO:" in l_u or "MUNICIPIO:" in l_u:
      partes_m = l.split(":", 1)
      cand_m = partes_m[1].strip() if len(partes_m) > 1 else ""
      if cand_m:
        cand_m = re.split(r"[-–/]", cand_m)[0].strip().upper()
        if (
            cand_m
            and len(cand_m) > 2
            and not any(x in cand_m for x in ["ATO", "CURSO", "RESOLU"])
        ):
          municipio_escola = cand_m
          break

  # --------------------------------------------------------------------------
  # 2. EXTRAÇÃO DOS CURSOS E ATOS (CORREÇÕES DAS COLUNAS E, H E K)
  # --------------------------------------------------------------------------
  atos_brutos = []

  for i, linha in enumerate(linhas):
    if PADRAO_CURSO_TECNICO.search(linha):
      curso_nome = linha.strip()
      bloco_linhas = linhas[max(0, i - 4) : min(len(linhas), i + 14)]
      contexto = " \n ".join(bloco_linhas)

      # COLUNA E: Captura o texto completo do Ato Regulatório
      ato_reg = ""
      for b_linha in bloco_linhas:
        if "ATO REGULATÓRIO:" in b_linha.upper():
          partes_ato = re.split(
              r"ATO REGULAT[OÓ]RIO\s*:", b_linha, flags=re.IGNORECASE
          )
          if len(partes_ato) > 1 and partes_ato[1].strip():
            ato_reg = partes_ato[1].strip()
          break
      if not ato_reg:
        m_ato = re.search(
            r"ATO REGULAT[OÓ]RIO\s*:\s*([^\n\r]+)", contexto, re.IGNORECASE
        )
        ato_reg = (
            m_ato.group(1).strip()
            if m_ato
            else "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E"
            " SUBSEQUENTE"
        )

      # Situação
      situacao = "REGULAR"
      if (
          "NÃO AUTORIZADO" in contexto.upper()
          or "NAO AUTORIZADO" in contexto.upper()
      ):
        continue
      elif "VENCIDO" in contexto.upper():
        situacao = "VENCIDO"

      # Município
      mun_curso = municipio_escola
      match_mun = re.search(
          r"MUNIC[ÍI]PIO(?:\s+DO\s+CURSO)?\s*:\s*([^:\n\r]+)",
          contexto,
          re.IGNORECASE,
      )
      if match_mun:
        m_c = (
            re.split(
                r"(?:ATO|SITUAÇÃO|CURSO|MODELO|Nº|VALIDADE)",
                match_mun.group(1),
                flags=re.IGNORECASE,
            )[0]
            .strip()
            .upper()
        )
        if m_c and len(m_c) > 2:
          mun_curso = m_c

      # COLUNA G: Modelo de Documento
      modelo_doc = (
          "Portaria" if "PORTARIA" in contexto.upper() else "Resolução CEE/MT"
      )

      # COLUNA H: Número real do Documento (ex: 114/2012, 145/2018)
      num_doc = ""
      m_num_label = re.search(
          r"(?:N[º°\.]?\s*DOCUMENTO|NUMERO\s*DOCUMENTO)\s*:\s*([0-9\/\-\.]+)",
          contexto,
          re.IGNORECASE,
      )
      if m_num_label:
        num_doc = m_num_label.group(1).strip()
      else:
        # Busca padrão numérico específico com ano: ex 114/2012
        m_num_regex = re.search(r"\b\d{1,4}\s*[\/-]\s*\d{4}\b", contexto)
        if m_num_regex:
          num_doc = m_num_regex.group(0).replace(" ", "").strip()
        else:
          num_doc = "S/N"

      # Validade
      datas_val = re.findall(r"\b\d{2}/\d{2}/\d{4}\b", contexto)
      dt_fim_ref = datetime(1900, 1, 1)

      if len(datas_val) >= 2:
        try:
          d1 = datetime.strptime(datas_val[0], "%d/%m/%Y")
          d2 = datetime.strptime(datas_val[1], "%d/%m/%Y")
          if d1 > d2:
            d1, d2 = d2, d1
          validade = f"{d1.strftime('%d/%m/%Y')} a {d2.strftime('%d/%m/%Y')}"
          dt_fim_ref = d2
        except Exception:
          validade = f"{datas_val[0]} a {datas_val[1]}"
      elif len(datas_val) == 1:
        validade = f"Até {datas_val[0]}"
        try:
          dt_fim_ref = datetime.strptime(datas_val[0], "%d/%m/%Y")
        except Exception:
          pass
      else:
        validade = "Não especificada"

      # Data de Publicação
      data_pub = ""
      m_pub = re.search(
          r"DATA\s+(?:DE\s+)?PUBLICA[CÇ][AÃ]O\s*:\s*(\d{2}/\d{2}/\d{4})",
          contexto,
          re.IGNORECASE,
      )
      if m_pub:
        data_pub = m_pub.group(1).strip()
      elif len(datas_val) >= 3:
        data_pub = datas_val[2]

      # COLUNA K: Página da Publicação
      pag_pub = ""
      m_pag = re.search(
          r"(?:P[ÁA]G\.?|P[ÁA]GINA|PAG)\s*[:\.]?\s*(\d+)",
          contexto,
          re.IGNORECASE,
      )
      if m_pag:
        pag_pub = m_pag.group(1).strip()

      atos_brutos.append({
          "Codigo_Instituicao": cod,
          "Nome_Instituicao": nome_escola,
          "Municipio_Curso": mun_curso,
          "Curso": curso_nome,
          "Ato_Regulatorio": ato_reg,
          "Situacao": situacao,
          "Modelo_Documento": modelo_doc,
          "Numero_Documento": num_doc,
          "Validade": validade,
          "Data_Publicacao": data_pub,
          "Pagina_Publicacao": pag_pub,
          "_data_referencia": dt_fim_ref,
      })

  # Consolidação por vigência mais recente
  atos_consolidados = {}
  for item in atos_brutos:
    chave = f"{normalizar_texto(item['Municipio_Curso'])}_{normalizar_texto(item['Curso'])}"
    if chave not in atos_consolidados:
      atos_consolidados[chave] = item
    else:
      if (
          item["_data_referencia"]
          > atos_consolidados[chave]["_data_referencia"]
      ):
        atos_consolidados[chave] = item

  resultado = []
  for item in atos_consolidados.values():
    item.pop("_data_referencia", None)
    resultado.append(item)

  return resultado


# 4. RASPAGEM E ENVIO
async def interceptar_requisicoes(route):
  if route.request.resource_type in ["image", "media", "font"]:
    await route.abort()
  else:
    await route.continue_()


async def processar_escola(sem, context, cod, idx, total, session_http):
  async with sem:
    url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
    print(f"[{idx}/{total}] Consultando cód. {cod}...")

    page = await context.new_page()
    await page.route("**/*", interceptar_requisicoes)

    try:
      await page.goto(url, timeout=22000)
      await page.wait_for_load_state("domcontentloaded")

      conteudo = await page.content()
      if "NENHUM REGISTRO" in conteudo.upper():
        await page.close()
        return

      btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
      if await btn_atos.count() == 0:
        await page.close()
        return

      await btn_atos.click(force=True, timeout=4000)
      await asyncio.sleep(0.5)
      await btn_atos.click(force=True, timeout=4000)

      seletor_btn_pdf = "input[value='IMPRIMIR PDF'], input[name*='BTNIMPRIMIR'], input[id*='BTNIMPRIMIR']"
      try:
        await page.wait_for_selector(
            seletor_btn_pdf, state="attached", timeout=8000
        )
      except Exception:
        await page.close()
        return

      caminho_pdf = os.path.join(PASTA_PDFS, f"atos_inst_{cod}.pdf")
      download_sucesso = False

      try:
        async with page.expect_download(timeout=10000) as download_info:
          await page.evaluate("""() => {
                        try {
                            if (typeof gx !== 'undefined' && gx.evt) {
                                gx.evt.execEvt("W0056E'IMPRIMIRPDF'.", this);
                                return true;
                            }
                            const el = document.querySelector("input[value='IMPRIMIR PDF'], input[name*='BTNIMPRIMIR']");
                            if (el) { el.click(); return true; }
                            return false;
                        } catch(e) { return false; }
                    }""")
        download = await download_info.value
        await download.save_as(caminho_pdf)
        download_sucesso = True
      except Exception:
        pass

      await page.close()

      if (
          download_sucesso
          and os.path.exists(caminho_pdf)
          and os.path.getsize(caminho_pdf) > 1000
      ):
        atos = extrair_atos_do_pdf(caminho_pdf, cod)

        # CORREÇÃO CIRÚRGICA 2: Envio para o seu doPost(e)
        if atos:
          escola_nome = atos[0]["Nome_Instituicao"]
          print(
              f"  ⭐ Escola Técnica Confirmada (Cód. {cod} - {escola_nome}):"
              f" {len(atos)} curso(s) mais recente(s)!"
          )

          async with lock:
            todos_atos_coletados.extend(atos)

          if URL_WEBHOOK_PLANILHA and session_http:
            payload = {
                "instituicao": cod,
                "escola": escola_nome,
                "dados": atos,  # 👈 Casa exatamente com seu: var listaAtos = corpo.dados
            }
            try:
              async with session_http.post(
                  URL_WEBHOOK_PLANILHA,
                  json=payload,
                  timeout=aiohttp.ClientTimeout(total=30),
              ) as resp:
                if resp.status == 200:
                  print(
                      f"  ☁️ {len(atos)} linha(s) gravada(s) na aba 'Atos' com"
                      " sucesso!"
                  )
                else:
                  print(f"  ⚠️ Retorno HTTP {resp.status} do Google Sheets")
            except Exception as e_envio:
              print(f"  ⚠️ Erro no envio ao Sheets: {e_envio}")
        else:
          # Exclui PDFs vazios ou de ensino fundamental/infantil
          try:
            os.remove(caminho_pdf)
          except Exception:
            pass

    except Exception as err:
      await page.close()
      print(f"  ⏩ Avançando cód. {cod}: {err}")


# 5. EXECUÇÃO PARALELA (5 NAVEGADORES)
async def main():
  sem = asyncio.Semaphore(6)

  async with async_playwright() as p:
    browser = await p.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
    )
    context = await browser.new_context(accept_downloads=True)

    async with aiohttp.ClientSession() as session_http:
      total = len(codigos_instituicoes)
      tarefas = [
          processar_escola(sem, context, cod, idx, total, session_http)
          for idx, cod in enumerate(codigos_instituicoes, start=1)
      ]
      await asyncio.gather(*tarefas)

    await browser.close()


if __name__ == "__main__":
  asyncio.run(main())

  if todos_atos_coletados:
    df = pd.DataFrame(todos_atos_coletados)
    df.to_excel("Atos_Detalhados_Todas_Colunas.xlsx", index=False)
  print(
      "\n🎉 Varredura finalizada! Todas as escolas técnicas foram gravadas na"
      " Planilha Google."
  )
