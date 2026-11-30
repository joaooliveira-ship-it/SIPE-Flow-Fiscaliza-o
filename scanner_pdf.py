import os
import re
import time
import requests
import pdfplumber
import pandas as pd
from playwright.sync_api import sync_playwright

# ==============================================================================
# 1. EXTRAÇÃO AUTOMÁTICA DOS 3.572 CÓDIGOS DIRETO DO PDF OFICIAL
# ==============================================================================
ARQUIVO_PDF_CODIGOS = "CÓDIGOS SIPE ESCOLAS.pdf"
codigos_instituicoes = []

if os.path.exists(ARQUIVO_PDF_CODIGOS):
    print(f"📖 Lendo {ARQUIVO_PDF_CODIGOS} para extrair os 3.572 cadastros...")
    with pdfplumber.open(ARQUIVO_PDF_CODIGOS) as pdf:
        for pag in pdf.pages:
            txt = pag.extract_text() or ""
            # Captura todos os números de códigos de instituições
            numeros = re.findall(r'\b\d{1,5}\b', txt)
            for n in numeros:
                num_int = int(n)
                # Filtro de sanidade de códigos válidos do SIPE
                if 1 <= num_int <= 99999:
                    codigos_instituicoes.append(num_int)

    # Remove duplicidades preservando a ordem
    codigos_instituicoes = list(dict.fromkeys(codigos_instituicoes))
    print(f"✅ Total de {len(codigos_instituicoes)} códigos únicos carregados com sucesso!\n")
else:
    print(f"⚠️ Arquivo {ARQUIVO_PDF_CODIGOS} não encontrado na raiz. Usando fallback de teste.")
    codigos_instituicoes = [1]

# Endpoint da Planilha Google (injetado via GitHub Secrets)
URL_WEBHOOK_DOCS = os.environ.get("WEBHOOK_DOCS_URL", "")

PASTA_PDFS = "documentos_pdf_oficiais"
os.makedirs(PASTA_PDFS, exist_ok=True)

# Cadastros a ignorar (saneamento de entidades não-escolares / erros conhecidos)
BLOQUEIO_ENTIDADES = ["ASSEMBLEIA LEGISLATIVA", "TRIBUNAL", "SECRETARIA"]

print("🚀 Iniciando Motor de Varredura e Filtragem de Ensino Técnico do CEE-MT...\n")

with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
    )
    context = browser.new_context(accept_downloads=True)
    page = context.new_page()

    for idx, cod in enumerate(codigos_instituicoes, start=1):
        url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
        print(f"[{idx}/{len(codigos_instituicoes)}] Consultando instituição cód. {cod}...")

        try:
            page.goto(url, timeout=35000)
            page.wait_for_load_state("domcontentloaded")
            time.sleep(1.5)

            # Trava contra cadastros que não existem no SIGEDUCA
            conteudo_tela = page.content().upper()
            if "NENHUM REGISTRO" in conteudo_tela or "ERRO DE APLICAÇÃO" in conteudo_tela:
                continue

            # Abre a aba de Atos da Instituição (duplo clique obrigatório)
            btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
            if not btn_atos.count():
                continue
                
            btn_atos.click()
            time.sleep(1)
            btn_atos.click()
            page.wait_for_timeout(3000)

            # Localiza o botão oficial "IMPRIMIR PDF"
            btn_pdf = page.locator("input[value='IMPRIMIR PDF'], input[name*='BTIMPRIMIR'], input[id*='BTIMPRIMIR']")
            if not btn_pdf.count():
                continue

            caminho_pdf = os.path.join(PASTA_PDFS, f"atos_oficiais_inst_{cod}.pdf")

            # Download do PDF oficial emitido pelo CEE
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

            # LEITURA, FILTRAGEM DE ENSINO TÉCNICO E ATO MAIS RECENTE
            if os.path.exists(caminho_pdf) and os.path.getsize(caminho_pdf) > 1000:
                with pdfplumber.open(caminho_pdf) as pdf:
                    texto_completo = ""
                    for pag in pdf.pages:
                        texto_completo += (pag.extract_text() or "") + "\n"

                    texto_upper = texto_completo.upper()

                    # 1. FILTRO DE ENSINO TÉCNICO
                    tem_tecnico = any(term in texto_upper for term in [
                        "TÉCNICO", "TECNICO", "HABILITAÇÃO PROFISSIONAL", "EDUCAÇÃO PROFISSIONAL"
                    ])

                    # 2. FILTRO ANTI-DUPLICIDADE / ENTIDADES INVÁLIDAS
                    eh_invalido = any(bloq in texto_upper for bloq in BLOQUEIO_ENTIDADES)

                    if tem_tecnico and not eh_invalido:
                        print(f"  ⭐ Escola Técnica identificada! Processando atos do cód. {cod}...")
                        
                        linhas = [l.strip() for l in texto_completo.splitlines() if l.strip()]
                        atos_escola = []

                        for l in linhas:
                            # Ignora cabeçalhos genéricos
                            if any(h in l.upper() for h in ["CONSELHO ESTADUAL DE EDUCAÇÃO", "SISTEMA INTEGRADO", "RELATÓRIO DE ATOS"]):
                                continue
                            if any(k in l.upper() for k in ["TÉCNICO", "TECNICO", "PORTARIA", "RESOLUÇÃO", "PARECER"]):
                                atos_escola.append(l)

                        # Envio imediato da escola técnica para a Planilha Google
                        if atos_escola and URL_WEBHOOK_DOCS:
                            payload = {
                                "instituicao": cod,
                                "total_atos": len(atos_escola),
                                "atos": [{"codigo_instituicao": cod, "conteudo_oficial_pdf": a} for a in atos_escola]
                            }
                            try:
                                requests.post(URL_WEBHOOK_DOCS, json=payload, timeout=30)
                                print(f"  ☁️ Atos da instituição {cod} enviados para a Planilha Google!")
                            except Exception as e_post:
                                print(f"  ⚠️ Erro no envio ao Sheets: {e_post}")
                    else:
                        # Se não for técnica ou for descarte, remove o PDF para não lotar o disco
                        try:
                            os.remove(caminho_pdf)
                        except Exception:
                            pass

        except Exception as erro:
            print(f"  ⚠️ Pulo no código {cod}: {erro}")

    browser.close()

print("\n🎉 Varredura completa dos 3.572 cadastros concluída com sucesso!")
