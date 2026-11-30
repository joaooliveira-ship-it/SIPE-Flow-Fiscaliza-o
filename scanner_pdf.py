import os
import re
import time
import requests
import pdfplumber
import pandas as pd
from playwright.sync_api import sync_playwright

# Lista de códigos de instituições (exemplo inicial: 96 Pelegrino Cipriani)
# Podemos expandir para a lista que você desejar
CODIGOS_INSTITUICOES = [96]

PASTA_PDFS = "downloads_pdfs"
os.makedirs(PASTA_PDFS, exist_ok=True)

dados_extraidos = []

print("🚀 Iniciando Robô de Download e Scanner de PDFs do SIPE/SIGEDUCA...\n")

with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
    )
    context = browser.new_context(accept_downloads=True)
    page = context.new_page()

    for idx, cod in enumerate(CODIGOS_INSTITUICOES, start=1):
        url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
        print(f"[{idx}/{len(CODIGOS_INSTITUICOES)}] Acessando instituição cód. {cod}...")

        try:
            page.goto(url, timeout=40000)
            page.wait_for_load_state("domcontentloaded")
            time.sleep(2)

            # Clica duas vezes na aba Atos da Instituição para abrir o painel
            btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
            btn_atos.click()
            time.sleep(1.5)
            btn_atos.click()
            page.wait_for_timeout(4000)

            # Localiza o botão "IMPRIMIR PDF"
            btn_pdf = page.locator("input[value='IMPRIMIR PDF'], input[name*='BTIMPRIMIR'], input[id*='BTIMPRIMIR'], text='IMPRIMIR PDF'")
            
            caminho_pdf = os.path.join(PASTA_PDFS, f"atos_instituicao_{cod}.pdf")

            print(f"📄 Disparando geração do PDF para o cód. {cod}...")
            
            # Tenta capturar tanto por download nativo quanto por popup de nova janela
            try:
                with page.expect_download(timeout=15000) as download_info:
                    btn_pdf.first.click()
                download = download_info.value
                download.save_as(caminho_pdf)
                print(f"✅ PDF baixado com sucesso: {caminho_pdf}")
            except Exception:
                # Se abrir em uma nova aba do navegador
                with context.expect_page(timeout=15000) as new_page_info:
                    btn_pdf.first.click()
                pdf_page = new_page_info.value
                pdf_page.wait_for_load_state("networkidle")
                # Se a URL direta for o PDF
                pdf_url = pdf_page.url
                if ".pdf" in pdf_url.lower():
                    r = requests.get(pdf_url, verify=False)
                    with open(caminho_pdf, "wb") as f:
                        f.write(r.content)
                    print(f"✅ PDF baixado via nova aba: {caminho_pdf}")
                pdf_page.close()

            # Leitura do PDF se foi baixado com sucesso
            if os.path.exists(caminho_pdf):
                print(f"🔍 Fazendo a varredura e extração de texto do PDF {caminho_pdf}...")
                with pdfplumber.open(caminho_pdf) as pdf:
                    for num_pag, pagina in enumerate(pdf.pages, start=1):
                        texto_pag = pagina.extract_text() or ""
                        
                        # Extração de tabelas caso o PDF esteja estruturado em grade
                        tabelas = pagina.extract_tables()
                        if tabelas:
                            for tabela in tabelas:
                                for linha in tabela:
                                    if linha and any(linha):
                                        linha_limpa = [str(c or "").strip() for c in linha]
                                        dados_extraidos.append({
                                            "codigo": cod,
                                            "pagina": num_pag,
                                            "tipo": "tabela",
                                            "conteudo": " | ".join(linha_limpa)
                                        })
                        else:
                            # Se o texto for corrido por linhas
                            for linha in texto_pag.splitlines():
                                linha_str = linha.strip()
                                if linha_str:
                                    dados_extraidos.append({
                                        "codigo": cod,
                                        "pagina": num_pag,
                                        "tipo": "texto",
                                        "conteudo": linha_str
                                    })
            else:
                print(f"⚠️ Não foi possível salvar o PDF para o código {cod}.")

        except Exception as err:
            print(f"❌ Erro ao processar instituição {cod}: {err}")

    browser.close()

# Salva o resultado preliminar da extração
if dados_extraidos:
    df = pd.DataFrame(dados_extraidos)
    df.to_excel("Resultado_Varredura_PDFs.xlsx", index=False)
    print(f"\n🎉 Varredura concluída! {len(dados_extraidos)} registros salvos em Resultado_Varredura_PDFs.xlsx")
else:
    print("\nℹ️ Nenhum dado extraído.")
