import os
import re
import time
import requests
import pdfplumber
import pandas as pd
from playwright.sync_api import sync_playwright

# 1. Configurações de Acesso
# Lista de instituições (iniciando com a Pelegrino Cipriani - 96)
CODIGOS_INSTITUICOES = [96]

# Endpoint seguro do Google Apps Script (injetado via GitHub Secrets)
URL_WEBHOOK_DOCS = os.environ.get("WEBHOOK_DOCS_URL", "")

PASTA_PDFS = "documentos_pdf_oficiais"
os.makedirs(PASTA_PDFS, exist_ok=True)

dados_finais = []

print("🚀 Iniciando Robô de Download Oficial de PDFs e Leitura Fidedigna...\n")

with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
    )
    context = browser.new_context(accept_downloads=True)
    page = context.new_page()

    for idx, cod in enumerate(CODIGOS_INSTITUICOES, start=1):
        url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
        print(f"[{idx}/{len(CODIGOS_INSTITUICOES)}] Conectando na instituição cód. {cod}...")

        try:
            page.goto(url, timeout=45000)
            page.wait_for_load_state("domcontentloaded")
            time.sleep(2)

            # Aciona a aba de Atos da Instituição (duplo clique para carregar a sessão ASP.NET)
            btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
            btn_atos.click()
            time.sleep(1.5)
            btn_atos.click()
            page.wait_for_timeout(4000)

            # Localiza o botão oficial "IMPRIMIR PDF"
            btn_pdf = page.locator("input[value='IMPRIMIR PDF'], input[name*='BTIMPRIMIR'], input[id*='BTIMPRIMIR']")
            caminho_pdf = os.path.join(PASTA_PDFS, f"atos_oficiais_inst_{cod}.pdf")

            print(f"📄 Solicitando geração do PDF oficial para cód. {cod}...")

            # Captura o download disparado pelo clique
            try:
                with page.expect_download(timeout=20000) as download_info:
                    btn_pdf.first.click()
                download = download_info.value
                download.save_as(caminho_pdf)
                print(f"✅ PDF Oficial gravado com sucesso em: {caminho_pdf}")
            except Exception as e_down:
                print(f"Tentando captura por nova aba/janela: {e_down}")
                with context.expect_page(timeout=20000) as new_page_info:
                    btn_pdf.first.click()
                pdf_page = new_page_info.value
                pdf_page.wait_for_load_state("networkidle")
                pdf_bytes = pdf_page.content()
                with open(caminho_pdf, "wb") as f:
                    f.write(pdf_bytes.encode('utf-8'))
                pdf_page.close()

            # LEITURA RIGOROSA DO PDF (DADOS OFICIAIS SEGUROS)
            if os.path.exists(caminho_pdf) and os.path.getsize(caminho_pdf) > 1000:
                print(f"🔍 Extraindo conteúdo textual fidedigno do PDF ({caminho_pdf})...")
                with pdfplumber.open(caminho_pdf) as pdf:
                    for num_pag, pag in enumerate(pdf.pages, start=1):
                        texto = pag.extract_text()
                        if not texto:
                            continue
                        
                        linhas = [l.strip() for l in texto.splitlines() if l.strip()]
                        for l in linhas:
                            # Ignora cabeçalhos genéricos
                            if any(termo in l.upper() for termo in ["CONSELHO ESTADUAL DE EDUCAÇÃO", "SISTEMA INTEGRADO", "RELATÓRIO DE ATOS"]):
                                continue
                            
                            dados_finais.append({
                                "codigo_instituicao": cod,
                                "pagina_pdf": num_pag,
                                "conteudo_oficial_pdf": l
                            })
                print(f"✓ Leitura do PDF da instituição {cod} concluída.")
            else:
                print(f"⚠️ O arquivo PDF não foi gerado ou está vazio para o código {cod}.")

        except Exception as erro:
            print(f"❌ Falha no processamento do código {cod}: {erro}")

    browser.close()

# 2. ENVIO AUTOMÁTICO PARA O GOOGLE DOCS ONLINE
if dados_finais:
    # Salva também cópia local de segurança
    df = pd.DataFrame(dados_finais)
    df.to_excel("Atos_Extraidos_Direto_Do_PDF.xlsx", index=False)
    
    if URL_WEBHOOK_DOCS and URL_WEBHOOK_DOCS.startswith("http"):
        print("\n☁️ Enviando dados extraídos para o Google Docs online...")
        try:
            payload = {
                "instituicoes": CODIGOS_INSTITUICOES,
                "total_registros": len(dados_finais),
                "atos": dados_finais
            }
            res = requests.post(URL_WEBHOOK_DOCS, json=payload, timeout=90)
            print(f"✅ Resposta do Google Docs: {res.text}")
        except Exception as e_envio:
            print(f"❌ Erro ao enviar para o Google Docs: {e_envio}")
    else:
        print("\nℹ️ URL_WEBHOOK_DOCS não configurada nos Secrets. Dados salvos apenas localmente.")
