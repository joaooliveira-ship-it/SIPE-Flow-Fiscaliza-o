import os
import re
import asyncio
import aiohttp
import unicodedata
from datetime import datetime
from pypdf import PdfReader
import pandas as pd
from playwright.async_api import async_playwright

def normalizar_texto(txt):
    if not txt:
        return ""
    return ''.join(c for c in unicodedata.normalize('NFD', str(txt)) if unicodedata.category(c) != 'Mn').upper().strip()

# ==============================================================================
# 1. CARREGAR OS CÓDIGOS DAS ESCOLAS
# ==============================================================================
arquivos_na_raiz = os.listdir(".")
arquivo_pdf = None
for nome in arquivos_na_raiz:
    nome_norm = normalizar_texto(nome)
    if nome.lower().endswith(".pdf") and ("CODIG" in nome_norm or "ESCOL" in nome_norm):
        arquivo_pdf = nome
        break

if not arquivo_pdf:
    pdfs = [f for f in arquivos_na_raiz if f.lower().endswith(".pdf")]
    if pdfs:
        arquivo_pdf = pdfs[0]

if not arquivo_pdf or not os.path.exists(arquivo_pdf):
    raise FileNotFoundError("❌ Arquivo PDF com os códigos das instituições não foi localizado.")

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
print(f"✅ Total: {len(codigos_instituicoes)} cadastros carregados para varredura completa!\n")

URL_WEBHOOK_DOCS = os.environ.get("WEBHOOK_DOCS_URL", "")
PASTA_PDFS = "documentos_pdf_oficiais"
os.makedirs(PASTA_PDFS, exist_ok=True)

PADRAO_CURSO_TECNICO = re.compile(
    r'(?:T[EÉ]CNIC[OA]\s+EM|ESPECIALIZA[CÇ][AÃ]O\s+PROFISSIONAL\s+DE\s+N[IÍ]VEL\s+T[EÉ]CNICO)\s+[A-ZÀ-Ú\s\-/]+',
    re.IGNORECASE
)

todos_atos_coletados = []
lock = asyncio.Lock()

# ==============================================================================
# 2. COMPARADOR DE DATAS (RETÉM O ATO MAIS RECENTE)
# ==============================================================================
def converter_data_fim(texto_validade, texto_pub):
    datas = re.findall(r'\b\d{2}/\d{2}/\d{4}\b', str(texto_validade or ""))
    if datas:
        try:
            return datetime.strptime(datas[-1], "%d/%m/%Y")
        except Exception:
            pass
    datas_pub = re.findall(r'\b\d{2}/\d{2}/\d{4}\b', str(texto_pub or ""))
    if datas_pub:
        try:
            return datetime.strptime(datas_pub[-1], "%d/%m/%Y")
        except Exception:
            pass
    return datetime(1900, 1, 1)

# ==============================================================================
# 3. EXTRAÇÃO DE TODAS AS PÁGINAS DO PDF E CONSOLIDAÇÃO
# ==============================================================================
def extrair_atos_completos_e_mais_recentes(texto_completo, cod):
    linhas = [l.strip() for l in texto_completo.splitlines() if l.strip()]

    # Identifica Nome da Escola e Município no Cabeçalho
    nome_escola = "Não identificado"
    municipio_padrao = "CUIABÁ"

    for idx, l in enumerate(linhas[:35]):
        l_upper = l.upper()
        if any(k in l_upper for k in ["UNIDADE ESCOLAR", "IDENTIFICAÇÃO DA MANTIDA", "INSTITUIÇÃO"]):
            partes = l.split(":", 1)
            cand = partes[1].strip() if len(partes) > 1 else (linhas[idx+1] if idx+1 < len(linhas) else "")
            cand = re.sub(r'^\d+\s*[-–]?\s*', '', cand).strip()
            cand = re.split(r'MUNIC[ÍI]PIO', cand, flags=re.IGNORECASE)[0].strip()
            if cand and not cand.isdigit() and len(cand) > 3:
                nome_escola = cand
        if "MUNICÍPIO" in l_upper or "MUNICIPIO" in l_upper:
            partes_m = l.split(":", 1)
            cand_m = partes_m[1].strip() if len(partes_m) > 1 else ""
            if cand_m:
                cand_m = re.split(r'[-–/]', cand_m)[0].strip().upper()
                if cand_m:
                    municipio_padrao = cand_m

    atos_brutos = []

    for i, linha in enumerate(linhas):
        match_curso = PADRAO_CURSO_TECNICO.search(linha)
        if match_curso:
            curso_nome = linha.strip()

            # Agrupa as 10 linhas que descrevem este curso
            bloco_linhas = linhas[i: i + 10]
            bloco_texto = " ".join(bloco_linhas)

            municipio_curso = municipio_padrao
            match_mun = re.search(r'MUNIC[ÍI]PIO(?:\s+DO\s+CURSO)?\s*:\s*([^:\n\r]+)', bloco_texto, re.IGNORECASE)
            if match_mun:
                m_cand = re.split(r'(?:ATO|SITUAÇÃO|CURSO|MODELO|Nº|VALIDADE)', match_mun.group(1), flags=re.IGNORECASE)[0].strip().upper()
                if m_cand and len(m_cand) > 2:
                    municipio_curso = m_cand

            ato_reg = "AUTORIZAÇÃO"
            for a in ["RENOVAÇÃO DE RECONHECIMENTO", "RECONHECIMENTO", "RENOVAÇÃO DE AUTORIZAÇÃO", "AUTORIZAÇÃO", "CREDENCIAMENTO"]:
                if a in bloco_texto.upper():
                    ato_reg = a
                    break

            situacao = "REGULAR"
            if "NÃO AUTORIZADO" in bloco_texto.upper():
                continue
            elif "VENCIDO" in bloco_texto.upper():
                situacao = "VENCIDO"

            modelo_doc = "Portaria" if "PORTARIA" in bloco_texto.upper() else "Resolução CEE/MT"
            match_doc = re.search(r'(?:PORTARIA|RESOLUÇÃO|PARECER)\s*(?:CEE/MT)?\s*(?:Nº|N°|NUMERO)?\s*([0-9\/\-\.]+)', bloco_texto, re.IGNORECASE)
            num_doc = match_doc.group(0).strip() if match_doc else modelo_doc

            datas = re.findall(r'\b\d{2}/\d{2}/\d{4}\b', bloco_texto)
            if len(datas) >= 2:
                validade = f"{datas[0]} a {datas[1]}"
            elif len(datas) == 1:
                validade = f"Até {datas[0]}"
            else:
                validade = "Não especificada"

            data_pub = datas[2] if len(datas) >= 3 else (datas[0] if datas else "")
            match_pag = re.search(r'(?:P[ÁA]G\.?|P[ÁA]GINA)\s*(\d+)', bloco_texto, re.IGNORECASE)
            pag_pub = match_pag.group(1).strip() if match_pag else ""

            dt_fim = converter_data_fim(validade, data_pub)

            atos_brutos.append({
                'Codigo_Instituicao': cod,
                'Nome_Instituicao': nome_escola,
                'Municipio_Curso': municipio_curso,
                'Curso': curso_nome,
                'Ato_Regulatorio': ato_reg,
                'Situacao': situacao,
                'Modelo_Documento': modelo_doc,
                'Numero_Documento': num_doc,
                'Validade': validade,
                'Data_Publicacao': data_pub,
                'Pagina_Publicacao': pag_pub,
                '_data_referencia': dt_fim
            })

    # Regra: Mantém somente o ato mais recente por (Município + Curso)
    atos_consolidados = {}
    for item in atos_brutos:
        chave = f"{normalizar_texto(item['Municipio_Curso'])}_{normalizar_texto(item['Curso'])}"
        if chave not in atos_consolidados:
            atos_consolidados[chave] = item
        else:
            if item['_data_referencia'] > atos_consolidados[chave]['_data_referencia']:
                atos_consolidados[chave] = item

    resultado_final = []
    for item in atos_consolidados.values():
        item.pop('_data_referencia', None)
        resultado_final.append(item)

    return resultado_final

# ==============================================================================
# 4. DISPARO ROBUSTO DO CLIQUE (COM BYPASS DE ELEMENT IS NOT VISIBLE)
# ==============================================================================
async def interceptar_requisicoes(route):
    if route.request.resource_type in ["image", "media", "font"]:
        await route.abort()
    else:
        await route.continue_()

async def clicar_imprimir_pdf_sem_travar(page):
    """Clica no botão de imprimir mesmo se o CSS estiver ocultando ou em aba de fundo."""
    seletor = "input[value='IMPRIMIR PDF'], input[name*='BTNIMPRIMIR'], input[name*='BTIMPRIMIR'], input[id*='BTNIMPRIMIR']"
    
    # 1. Tenta clique forçado (ignora checks de visibilidade do Playwright)
    try:
        btn = page.locator(seletor).first
        await btn.click(force=True, timeout=2000)
        return True
    except Exception:
        pass

    # 2. Se falhar, executa o click via injeção direta de JavaScript no DOM
    try:
        clicado = await page.evaluate("""() => {
            const el = document.querySelector("input[value='IMPRIMIR PDF'], input[name*='BTNIMPRIMIR'], input[name*='BTIMPRIMIR'], input[id*='BTNIMPRIMIR']");
            if (el) {
                el.click();
                return true;
            }
            return false;
        }""")
        return clicado
    except Exception:
        return False

# ==============================================================================
# 5. TRABALHADOR DE VARREDURA
# ==============================================================================
async def processar_escola(sem, context, cod, idx, total, session_http):
    async with sem:
        url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
        print(f"[{idx}/{total}] Consultando cód. {cod}...")

        page = await context.new_page()
        await page.route("**/*", interceptar_requisicoes)

        try:
            await page.goto(url, timeout=18000)
            await page.wait_for_load_state("domcontentloaded")

            conteudo = await page.content()
            if "NENHUM REGISTRO" in conteudo.upper():
                await page.close()
                return

            btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
            if await btn_atos.count() == 0:
                await page.close()
                return

            # Abre a aba de atos da instituição
            await btn_atos.click(force=True, timeout=3000)
            await asyncio.sleep(0.4)
            await btn_atos.click(force=True, timeout=3000)
            await page.wait_for_timeout(1500)

            caminho_pdf = os.path.join(PASTA_PDFS, f"atos_inst_{cod}.pdf")

            # Dispara o download e aciona o clique blindado
            sucesso_download = False
            try:
                async with page.expect_download(timeout=8000) as download_info:
                    clicou = await clicar_imprimir_pdf_sem_travar(page)
                    if not clicou:
                        await page.close()
                        return
                download = await download_info.value
                await download.save_as(caminho_pdf)
                sucesso_download = True
            except Exception:
                # Tenta capturar se abriu em nova aba (popup)
                try:
                    async with context.expect_page(timeout=6000) as new_page_info:
                        await clicar_imprimir_pdf_sem_travar(page)
                    pdf_page = await new_page_info.value
                    await pdf_page.wait_for_load_state("networkidle")
                    with open(caminho_pdf, "wb") as f:
                        f.write((await pdf_page.content()).encode('utf-8'))
                    await pdf_page.close()
                    sucesso_download = True
                except Exception:
                    pass

            await page.close()

            # Se baixou o PDF oficial, extrai todas as páginas
            if sucesso_download and os.path.exists(caminho_pdf) and os.path.getsize(caminho_pdf) > 1000:
                reader_doc = PdfReader(caminho_pdf)
                texto_completo = "\n".join([(p.extract_text() or "") for p in reader_doc.pages])

                atos = extrair_atos_completos_e_mais_recentes(texto_completo, cod)

                if atos:
                    escola_nome = atos[0]['Nome_Instituicao']
                    print(f"  ⭐ Escola Técnica Confirmada (Cód. {cod} - {escola_nome}): {len(atos)} curso(s) mais recente(s) consolidado(s)!")

                    async with lock:
                        todos_atos_coletados.extend(atos)

                    if URL_WEBHOOK_DOCS and session_http:
                        try:
                            payload = {
                                "tipo": "ATOS_COMPLETOS",
                                "instituicao": cod,
                                "escola": escola_nome,
                                "dados": atos
                            }
                            async with session_http.post(URL_WEBHOOK_DOCS, json=payload, timeout=aiohttp.ClientTimeout(total=25)) as resp:
                                if resp.status == 200:
                                    print(f"  ☁️ {len(atos)} curso(s) do cód. {cod} gravados na Planilha Google!")
                                else:
                                    print(f"  ⚠️ Retorno HTTP {resp.status} do Google Sheets para cód. {cod}")
                        except Exception as e_envio:
                            print(f"  ⚠️ Erro no envio ao Sheets: {e_envio}")
                else:
                    try:
                        os.remove(caminho_pdf)
                    except Exception:
                        pass

        except Exception as err:
            await page.close()
            print(f"  ⏩ Avançando cód. {cod}: {err}")

# ==============================================================================
# 6. EXECUÇÃO PARALELA (4 NAVEGADORES)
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

    if todos_atos_coletados:
        df = pd.DataFrame(todos_atos_coletados)
        df.to_excel("Atos_Detalhados_Todas_Colunas.xlsx", index=False)
    print("\n🎉 Varredura finalizada com sucesso! Todos os cursos mais recentes consolidados.")
