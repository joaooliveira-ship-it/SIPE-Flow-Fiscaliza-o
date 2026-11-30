import os
import re
import time
import requests
import pdfplumber
import unicodedata
import pandas as pd
from playwright.sync_api import sync_playwright

def normalizar_texto(txt):
    return ''.join(c for c in unicodedata.normalize('NFD', txt) if unicodedata.category(c) != 'Mn').upper()

# ==============================================================================
# 1. LOCALIZAÇÃO BLINDADA DO ARQUIVO PDF DE CÓDIGOS
# ==============================================================================
arquivos_na_raiz = os.listdir(".")
print("📁 Arquivos detectados no repositório:", arquivos_na_raiz)

arquivo_pdf = None
for nome in arquivos_na_raiz:
    nome_norm = normalizar_texto(nome)
    # Procura qualquer PDF que contenha CODIGO ou ESCOLA
    if nome.lower().endswith(".pdf") and ("CODIG" in nome_norm or "ESCOL" in nome_norm):
        arquivo_pdf = nome
        break

if not arquivo_pdf:
    # Se ainda não achou, pega o primeiro arquivo PDF que existir na raiz
    pdfs_encontrados = [f for f in arquivos_na_raiz if f.lower().endswith(".pdf")]
    if pdfs_encontrados:
        arquivo_pdf = pdfs_encontrados[0]

if not arquivo_pdf or not os.path.exists(arquivo_pdf):
    raise FileNotFoundError(f"❌ Não foi possível encontrar o arquivo PDF na raiz. Arquivos presentes: {arquivos_na_raiz}")

print(f"📖 Lendo o arquivo oficial identificado: '{arquivo_pdf}'...")
codigos_instituicoes = []

with pdfplumber.open(arquivo_pdf) as pdf:
    for num_pag, pag in enumerate(pdf.pages, start=1):
        txt = pag.extract_text() or ""
        # Captura sequências numéricas de códigos do SIPE
        numeros = re.findall(r'\b\d{1,5}\b', txt)
        for n in numeros:
            num = int(n)
            # Evita capturar números de página isolados
            if 1 <= num <= 99999:
                codigos_instituicoes.append(num)

codigos_instituicoes = list(dict.fromkeys(codigos_instituicoes))
print(f"✅ Total de {len(codigos_instituicoes)} cadastros carregados para triagem regulatória!\n")

URL_WEBHOOK_DOCS = os.environ.get("WEBHOOK_DOCS_URL", "")
PASTA_PDFS = "documentos_pdf_oficiais"
os.makedirs(PASTA_PDFS, exist_ok=True)

# 2. PADRÕES NORMATIVOS DO CEE-MT PARA EDUCAÇÃO PROFISSIONAL TÉCNICA
PADRAO_CURSO_TECNICO = re.compile(r'T[EÉ]CNIC[OA]\s+EM\s+[A-ZÀ-Ú\s]+', re.IGNORECASE)
PADROES_ATOS_VALIDOS = ["AUTORIZA", "RECONHEC", "RENOVA", "CREDENCI"]

def eh_escola_tecnica_legitima(texto_completo):
    texto_upper = texto_completo.upper()
    tem_modalidade = any(m in texto_upper for m in [
        "EDUCAÇÃO PROFISSIONAL", "HABILITAÇÃO PROFISSIONAL", "ENSINO TÉCNICO"
    ]) or bool(PADRAO_CURSO_TECNICO.search(texto_completo))
    tem_ato_regulatorio = any(a in texto_upper for a in PADROES_ATOS_VALIDOS)
    return tem_modalidade and tem_ato_regulatorio

def extrair_atos_mais_recentes(linhas):
    cursos_identificados = {}
    for l in linhas:
        l_upper = l.upper()
        if any(h in l_upper for h in ["CONSELHO ESTADUAL", "SISTEMA INTEGRADO", "RELATÓRIO DE ATOS", "PÁGINA"]):
            continue
        match_curso = PADRAO_CURSO_TECNICO.search(l)
        if match_curso:
            nome_curso = match_curso.group(0).strip().upper()
            cursos_identificados[nome_curso] = l
    return list(cursos_identificados.values())

# 3. EXECUÇÃO DO SCANNER HEADLESS
dados_finais = []

with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
    )
    context = browser.new_context(accept_downloads=True)
    page = context.new_page()

    for idx, cod in enumerate(codigos_instituicoes, start=1):
        url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
        print(f"[{idx}/{len(codigos_instituicoes)}] Verificando cadastro cód. {cod}...")

        try:
            page.goto(url, timeout=35000)
            page.wait_for_load_state("domcontentloaded")
            time.sleep(1.5)

            if "NENHUM REGISTRO" in page.content().upper():
                continue

            btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
            if btn_atos.count() == 0:
                continue

            btn_atos.click()
            time.sleep(1)
            btn_atos.click()
            page.wait_for_timeout(3000)

            btn_pdf = page.locator("input[value='IMPRIMIR PDF'], input[name*='BTIMPRIMIR'], input[id*='BTIMPRIMIR']")
            if btn_pdf.count() == 0:
                continue

            caminho_pdf = os.path.join(PASTA_PDFS, f"atos_oficiais_inst_{cod}.pdf")

            try:
                with page.expect_download(timeout=12000) as download_info:
                    btn_pdf.first.click()
                download = download_info.value
                download.save_as(caminho_pdf)
            except Exception:
                with context.expect_page(timeout=12000) as new_page_info:
                    btn_pdf.first.click()
                pdf_page = new_page_info.value
                pdf_page.wait_for_load_state("networkidle")
                with open(caminho_pdf, "wb") as f:
                    f.write(pdf_page.content().encode('utf-8'))
                pdf_page.close()

            if os.path.exists(caminho_pdf) and os.path.getsize(caminho_pdf) > 1000:
                with pdfplumber.open(caminho_pdf) as pdf_doc:
                    texto_completo = "\n".join([(p.extract_text() or "") for p in pdf_doc.pages])

                if eh_escola_tecnica_legitima(texto_completo):
                    linhas = [l.strip() for l in texto_completo.splitlines() if l.strip()]
                    atos_filtrados = extrair_atos_mais_recentes(linhas)

                    if atos_filtrados:
                        print(f"  ⭐ Escola Técnica Confirmada (Cód. {cod}): {len(atos_filtrados)} curso(s).")
                        payload_atos = []
                        for ato in atos_filtrados:
                            dados_finais.append({"codigo": cod, "ato": ato})
                            payload_atos.append({"codigo_instituicao": cod, "conteudo_oficial_pdf": ato})

                        if URL_WEBHOOK_DOCS:
                            try:
                                requests.post(URL_WEBHOOK_DOCS, json={
                                    "instituicao": cod,
                                    "total_atos": len(payload_atos),
                                    "atos": payload_atos
                                }, timeout=25)
                                print(f"  ☁️ Atos enviados para a Planilha Google!")
                            except Exception as e_envio:
                                print(f"  ⚠️ Erro no envio ao Sheets: {e_envio}")
                else:
                    try:
                        os.remove(caminho_pdf)
                    except Exception:
                        pass

        except Exception as err:
            print(f"  ⚠️ Pulo ou erro no código {cod}: {err}")

    browser.close()

df = pd.DataFrame(dados_finais if dados_finais else [{"codigo": "-", "ato": "Nenhum curso técnico identificado"}])
df.to_excel("Atos_Extraidos_Direto_Do_PDF.xlsx", index=False)
print("\n🎉 Varredura concluída!")
