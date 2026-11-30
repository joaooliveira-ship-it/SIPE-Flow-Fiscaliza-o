import os
import re
import asyncio
import aiohttp
import unicodedata
from bs4 import BeautifulSoup
from pypdf import PdfReader
import pandas as pd
from playwright.async_api import async_playwright

def normalizar_texto(txt):
    return ''.join(c for c in unicodedata.normalize('NFD', txt) if unicodedata.category(c) != 'Mn').upper()

# ==============================================================================
# 1. CARREGAR TODOS OS CÓDIGOS DO PDF DO CEE-MT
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
        arquivo_pdf = pdfs_encontrados

if not arquivo_pdf or not os.path.exists(arquivo_pdf):
    raise FileNotFoundError("❌ Arquivo PDF com os códigos não foi localizado.")

print(f"📖 Lendo códigos de: '{arquivo_pdf}'...")
codigos_instituicoes = []

reader = PdfReader(arquivo_pdf)
for pag in reader.pages:
    txt = pag.extract_text() or ""
    for n in re.findall(r'\b\d{1,5}\b', txt):
        num = int(n)
        if 1 <= num <= 99999:
            codigos_instituicoes.append(num)

codigos_instituicoes = list(dict.fromkeys(codigos_instituicoes))
print(f"✅ Total: {len(codigos_instituicoes)} instituições carregadas para varredura completa!\n")

URL_WEBHOOK_DOCS = os.environ.get("WEBHOOK_DOCS_URL", "")

todos_atos_coletados = []
lock = asyncio.Lock()

# Descarta imagens e fontes para abrir a tela em <1s
async def interceptar_requisicoes(route):
    if route.request.resource_type in ["image", "media", "font"]:
        await route.abort()
    else:
        await route.continue_()

# ==============================================================================
# 2. FUNÇÃO QUE PARSEIA TODAS AS COLUNAS SOLICITADAS
# ==============================================================================
def extrair_campos_completos(conteudo_html, cod, nome_escola):
    soup = BeautifulSoup(conteudo_html, 'html.parser')
    elementos = soup.find_all(['table', 'div'])
    atos_encontrados = []

    rotulos = [
        "Ato Regulatório", "Situação", "Curso", "Município do Curso",
        "Modelo de Documento", "Nº Documento", "Validade", "Data de Publicação",
        r"Pág\.", "Parecer", "Ato"
    ]
    padrao_delimitador = r"(?=(?:" + "|".join(rotulos) + r")\s*:|$)"

    for elem in elementos:
        txt = elem.get_text(separator='\n', strip=True)
        if "ATO REGULATÓRIO:" in txt.upper() and "MODELO DE DOCUMENTO:" in txt.upper():
            if "MOSTRAR ATOS:" in txt.upper() or txt.upper().count("ATO REGULATÓRIO:") > 1:
                continue

            def pegar_campo(label):
                p = rf'{label}\s*:\s*(.*?){padrao_delimitador}'
                m = re.search(p, txt, flags=re.IGNORECASE | re.DOTALL)
                if m:
                    lns = [l.strip() for l in m.group(1).strip().splitlines() if l.strip()]
                    return " ".join(lns)
                return ""

            curso_bruto = pegar_campo("Curso")
            curso_limpo = re.sub(r'\s+', ' ', curso_bruto).strip()

            if not curso_limpo or curso_limpo in ["-", "--", "NÃO INFORMADO"]:
                continue

            texto_curso = curso_limpo.upper()
            if not ("TECNICO" in texto_curso or "TÉCNICO" in texto_curso or "PROFISSIONAL" in texto_curso):
                continue

            situacao = pegar_campo("Situação")
            if "NÃO AUTORIZADO" in situacao.upper() or "NAO AUTORIZADO" in situacao.upper():
                continue

            ato_reg = pegar_campo("Ato Regulatório")
            mun_curso = pegar_campo("Município do Curso")
            mun_limpo = re.sub(r'[\r\n\t]+', ' ', mun_curso).strip().upper()
            mun_limpo = re.sub(r'\s+', ' ', mun_limpo)

            validade = pegar_campo("Validade")
            data_pub = pegar_campo("Data de Publicação")
            modelo_doc = pegar_campo("Modelo de Documento")
            num_doc = pegar_campo("Nº Documento")
            pag_pub = pegar_campo(r"Pág\.")

            item = {
                'Codigo_Instituicao': cod,
                'Nome_Instituicao': nome_escola,
                'Municipio_Curso': mun_limpo,
                'Curso': curso_limpo,
                'Ato_Regulatorio': ato_reg,
                'Situacao': situacao,
                'Modelo_Documento': modelo_doc,
                'Numero_Documento': num_doc,
                'Validade': validade,
                'Data_Publicacao': data_pub,
                'Pagina_Publicacao': pag_pub
            }
            atos_encontrados.append(item)

    return atos_encontrados

# ==============================================================================
# 3. TRABALHADOR DE RASPAGEM
# ==============================================================================
async def processar_escola(sem, context, cod, idx, total, session_http):
    async with sem:
        url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
        print(f"[{idx}/{total}] Consultando cód. {cod}...")
        
        page = await context.new_page()
        await page.route("**/*", interceptar_requisicoes)

        try:
            await page.goto(url, timeout=15000)
            await page.wait_for_load_state("domcontentloaded")

            conteudo_inicial = await page.content()
            if "NENHUM REGISTRO" in conteudo_inicial.upper():
                await page.close()
                return

            btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
            if await btn_atos.count() == 0:
                await page.close()
                return

            # Extração do Nome da Instituição no cabeçalho
            soup_head = BeautifulSoup(conteudo_inicial, 'html.parser')
            nome_escola = "Não identificado"
            linhas_geral = [l.strip() for l in soup_head.get_text(separator='\n').splitlines() if l.strip()]
            for id_l, l in enumerate(linhas_geral):
                if "UNIDADE ESCOLAR" in l.upper() or "IDENTIFICAÇÃO DA MANTIDA" in l.upper():
                    cands = []
                    if ":" in l:
                        cands.append(l.split(":", 1)[-1].strip())
                    for off in [1, 2]:
                        if id_l + off < len(linhas_geral):
                            cands.append(linhas_geral[id_l + off].strip())
                    for c in cands:
                        c_limpo = re.sub(r'^\d+\s*[-–]?\s*', '', c).strip()
                        c_limpo = re.split(r'MUNIC[ÍI]PIO', c_limpo, flags=re.IGNORECASE)[0].strip()
                        if c_limpo and not c_limpo.isdigit() and len(c_limpo) > 3:
                            nome_escola = c_limpo
                            break
                    if nome_escola != "Não identificado":
                        break

            # Clica para abrir os atos
            await btn_atos.click(timeout=4000)
            await asyncio.sleep(0.4)
            await btn_atos.click(timeout=4000)
            await page.wait_for_timeout(3500)

            # Extrai os atos com todos os campos estruturados
            html_atos = await page.content()
            atos = extrair_campos_completos(html_atos, cod, nome_escola)

            if atos:
                print(f"  ⭐ Escola Técnica Confirmada (Cód. {cod} - {nome_escola}): {len(atos)} curso(s) com todas as 11 colunas!")
                async with lock:
                    todos_atos_coletados.extend(atos)

                # Despacha o pacote completo para a Planilha Google
                if URL_WEBHOOK_DOCS and session_http:
                    try:
                        payload = {
                            "tipo": "ATOS_COMPLETOS",
                            "instituicao": cod,
                            "escola": nome_escola,
                            "dados": atos
                        }
                        async with session_http.post(URL_WEBHOOK_DOCS, json=payload, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                            if resp.status == 200:
                                print(f"  ☁️ Linhas do cód. {cod} gravadas com sucesso na Planilha!")
                    except Exception as e_envio:
                        print(f"  ⚠️ Erro no envio ao Sheets: {e_envio}")

            await page.close()

        except Exception as err:
            await page.close()
            print(f"  ⏩ Avançando cód. {cod}: {err}")

# ==============================================================================
# 4. DISPARO PARALELO
# ==============================================================================
async def main():
    sem = asyncio.Semaphore(4)

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
        )
        context = await browser.new_context()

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

    df = pd.DataFrame(todos_atos_coletados)
    df.to_excel("Atos_Detalhados_Todas_Colunas.xlsx", index=False)
    print("\n🎉 Varredura finalizada com todas as colunas preenchidas com sucesso!")
