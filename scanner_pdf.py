import os
import re
import time
import pdfplumber
import pandas as pd
from playwright.sync_api import sync_playwright

# Lista de instituições (iniciando com a Pelegrino Cipriani - 96)
CODIGOS_INSTITUICOES = [96]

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
                # Se abriu o visualizador de PDF na aba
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
                        
                        # Processa as linhas do PDF
                        linhas = [l.strip() for l in texto.splitlines() if l.strip()]
                        for l in linhas:
                            # Filtra cabeçalhos repetitivos do relatório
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

# Gravação da base auditada
if dados_finais:
    df = pd.DataFrame(dados_finais)
    arquivo_excel = "Atos_Extraidos_Direto_Do_PDF.xlsx"
    df.to_excel(arquivo_excel, index=False)
    print(f"\n🎉 Processamento concluído com segurança documental! Gerado: {arquivo_excel}")
