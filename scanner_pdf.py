import os
import re
import asyncio
import aiohttp
import unicodedata
from pypdf import PdfReader
import pandas as pd
from playwright.async_api import async_playwright

def normalizar_texto(txt):
    return ''.join(c for c in unicodedata.normalize('NFD', txt) if unicodedata.category(c) != 'Mn').upper()

# ==============================================================================
# 1. LEITURA INTEGRAL DE TODOS OS CÓDIGOS DO PDF DO CEE/MT
# ==============================================================================
arquivos_na_raiz = os.listdir(".")
arquivo_pdf = None
for nome in arquivos_na_raiz:
    nome_norm = normalizar_texto(nome)
    if nome.lower().endswith(".pdf") and ("CODIG" in nome_norm or "ESCOL" in nome_norm):
        arquivo_pdf = nome
        break

if not arquivo_pdf:
    pdfs_encontrados = [f for f in arquivos_na_raiz if f.lower().endswith(".pdf")]
    if pdfs_encontrados:
        arquivo_pdf = pdfs_encontrados[0]

if not arquivo_pdf or not os.path.exists(arquivo_pdf):
    raise FileNotFoundError("❌ Arquivo PDF com os códigos não foi localizado na raiz do repositório.")

print(f"📖 Extraindo lista completa de códigos de: '{arquivo_pdf}'...")
codigos_instituicoes = []

reader = PdfReader(arquivo_pdf)
for pag in reader.pages:
    txt = pag.extract_text() or ""
    for n in re.findall(r'\b\d{1,5}\b', txt):
        num = int(n)
        if 1 <= num <= 99999:
            codigos_instituicoes.append(num)

# Mantém todos os códigos únicos na ordem original do arquivo
codigos_instituicoes = list(dict.fromkeys(codigos_instituicoes))
print(f"✅ BASE COMPLETA CARREGADA: {len(codigos_instituicoes)} cadastros serão varridos!\n")

URL_WEBHOOK_DOCS = os.environ.get("WEBHOOK_DOCS_URL", "")
PASTA_PDFS = "documentos_pdf_oficiais"
os.makedirs(PASTA_PDFS, exist_ok=True)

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

dados_finais = []
lock = asyncio.Lock()

async def interceptar_requisicoes(route):
    # Descarta apenas arquivos pesados de imagem e fontes, mantendo o HTML e scripts ASP.NET
    if route.request.resource_type in ["image", "media", "font"]:
        await route.abort()
    else:
        await route.continue_()

# ==============================================================================
# 2. RASPAGEM DA INSTITUIÇÃO COM ESPERA REAL DO POSTBACK DO SIGEDUCA
# ==============================================================================
async def processar_escola(sem, context, cod, idx, total, session_http):
    async with sem:
        url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
        print(f"[{idx}/{total}] Consultando instituição cód. {cod}...")
        
        page = await context.new_page()
        await page.route("**/*", interceptar_requisicoes)

        try:
            await page.goto(url, timeout=15000)
            await page.wait_for_load_state("domcontentloaded")

            conteudo = await page.content()
            if "NENHUM REGISTRO" in conteudo.upper():
                await page.close()
                return

            btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
            if await btn_atos.count() == 0:
                await page.close()
                return

            # Clique duplo para disparar a troca de aba
            await btn_atos.click(timeout=4000)
            await asyncio.sleep(0.4)
            await btn_atos.click(timeout=4000)
            
            # ESPERA REAL DO SERVIDOR SEDUC: aguarda o botão IMPRIMIR PDF carregar no DOM
            btn_pdf = page.locator("input[value='IMPRIMIR PDF'], input[name*='BTIMPRIMIR'], input[id*='BTIMPRIMIR']")
            try:
                await btn_pdf.first.wait_for(state="attached", timeout=4000)
            except Exception:
                # Se não apareceu em 4s, a escola não tem atos cadastrados
                await page.close()
                return

            caminho_pdf = os.path.join(PASTA_PDFS, f"atos_oficiais_inst_{cod}.pdf")

            try:
                async with page.expect_download(timeout=8000) as download_info:
                    await btn_pdf.first.click(timeout=4000)
                download = await download_info.value
                await download.save_as(caminho_pdf)
            except Exception:
                async with context.expect_page(timeout=8000) as new_page_info:
                    await btn_pdf.first.click(timeout=4000)
                pdf_page = await new_page_info.value
                await pdf_page.wait_for_load_state("networkidle")
                with open(caminho_pdf, "wb") as f:
                    f.write((await pdf_page.content()).encode('utf-8'))
                await pdf_page.close()

            await page.close()

            # EXTRAÇÃO DO TEXTO COM PYPDF (em milissegundos)
            if os.path.exists(caminho_pdf) and os.path.getsize(caminho_pdf) > 1000:
                reader_doc = PdfReader(caminho_pdf)
                texto_completo = "\n".join([(p.extract_text() or "") for p in reader_doc.pages])

                if eh_escola_tecnica_legitima(texto_completo):
                    linhas = [l.strip() for l in texto_completo.splitlines() if l.strip()]
                    atos_filtrados = extrair_atos_mais_recentes(linhas)

                    if atos_filtrados:
                        print(f"  ⭐ Escola Técnica Confirmada (Cód. {cod}): {len(atos_filtrados)} curso(s) encontrados!")
                        payload_atos = []
                        async with lock:
                            for ato in atos_filtrados:
                                dados_finais.append({"codigo": cod, "ato": ato})
                                payload_atos.append({"codigo_instituicao": cod, "conteudo_oficial_pdf": ato})

                        if URL_WEBHOOK_DOCS and session_http:
                            try:
                                payload = {
                                    "instituicao": cod,
                                    "total_atos": len(payload_atos),
                                    "atos": payload_atos
                                }
                                async with session_http.post(URL_WEBHOOK_DOCS, json=payload, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                                    if resp.status == 200:
                                        print(f"  ☁️ Atos do cód. {cod} enviados para a Planilha Google!")
                            except Exception as e_envio:
                                print(f"  ⚠️ Erro no envio ao Sheets: {e_envio}")
                else:
                    try:
                        os.remove(caminho_pdf)
                    except Exception:
                        pass

        except Exception as err:
            await page.close()
            print(f"  ⏩ Avançando código {cod}: {err}")

# ==============================================================================
# 3. ESTEIRA PARALELA (4 TRABALHADORES SIMULTÂNEOS)
# ==============================================================================
async def main():
    sem = asyncio.Semaphore(4)

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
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

    df = pd.DataFrame(dados_finais if dados_finais else [{"codigo": "-", "ato": "Nenhum curso técnico identificado"}])
    df.to_excel("Atos_Extraidos_Direto_Do_PDF.xlsx", index=False)
    print("\n🎉 Varredura completa dos mais de 3.500 cadastros finalizada!")
