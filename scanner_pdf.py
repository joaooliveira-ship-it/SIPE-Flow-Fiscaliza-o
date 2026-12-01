import io
import os
import re
import time
import unicodedata
from datetime import datetime
from playwright.sync_api import sync_playwright
from pypdf import PdfReader
import requests

def normalizar(txt):
    if not txt:
        return ""
    txt = "".join(c for c in unicodedata.normalize("NFD", str(txt)) if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", txt.upper()).strip()

# URL do Webhook do Google Apps Script
URL_PLANILHA = os.environ.get("URL_GOOGLE_PLANILHA") or os.environ.get("WEBHOOK_DOCS_URL") or ""

# 🎯 Instituição de teste blindada (adicione aqui a lista com os códigos que deseja varrer)
ID_INSTITUICAO_TESTE = 96
codigos = [ID_INSTITUICAO_TESTE]

print(f"📖 {len(codigos)} instituições na fila de extração.\n")

# ==============================================================================
# MEMÓRIA GLOBAL DE ATOS (TRAVA CONTRA CONTAMINAÇÃO CADASTRAL DO SIGEDUCA)
# ==============================================================================
# Registra atos já atribuídos a escolas legítimas no formato:
# (num_doc_normalizado, data_pub, curso_normalizado) -> cod_instituicao_dona
ATOS_REGISTRADOS_GLOBAL = {}


# ==============================================================================
# 1. IDENTIFICADOR DE MODALIDADES TÉCNICAS
# ==============================================================================
def identificar_modalidade(ato_bruto):
    norm = re.sub(r"[^A-Z0-9]", "", normalizar(ato_bruto))
    
    if any(p in norm for p in ["POLO", "MUDANCA", "CREDENCIAMENTO", "NOVAAUTORIZACAO"]):
        return None
        
    if "AUTORIZACAODECURSO" in norm or norm.endswith("AUTORIZACAOCURSO"):
        return "AUTORIZAÇÃO DE CURSO"
        
    if "ESPECIALIZA" in norm:
        if "EAD" in norm:
            return "ESPECIALIZAÇÃO TÉCNICA DE NIVEL MÉDIO EAD"
        return "ESPECIALIZAÇÃO DE EDUCAÇÃO PROFISSIONAL NIVEL MÉDIO"
        
    if "TURMASESPECIAIS" in norm or "TURMAESPECIAL" in norm:
        if "CONVALIDACAO" in norm:
            return "AUTORIZAÇÃO PARA TURMAS ESPECIAIS CONVALIDAÇÃO DE ESTUDOS"
        return "AUTORIZAÇÃO PARA TURMAS ESPECIAIS"
        
    if "FORADESEDE" in norm or "FORADSEDE" in norm:
        if "CONVALIDACAO" in norm:
            return "AUTORIZAÇÃO DA EDUCAÇÃO PROFISSIONAL TECNICA DE NIVEL MÉDIO FORA DE SEDE CONVALIDAÇÃO DE ESTUDOS"
        if "ARTICULADO" in norm:
            return "AUTORIZAÇÃO CURSO FORA DE SEDE ARTICULADO CONCOMITANTE E SUBSEQUENTE"
        return "AUTORIZAÇÃO DA EDUCAÇÃO PROFISSIONAL TECNICA DE NIVEL MÉDIO FORA DE SEDE"
        
    if any(k in norm for k in ["CONCOMITANTE", "SUBSEQ", "INTEGRADO", "ARTICULADO"]):
        is_ead = "EAD" in norm
        is_articulado = "ARTICULADO" in norm
        is_convalida = "CONVALIDA" in norm
        
        if is_ead:
            if is_articulado:
                return "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE EM EAD"
            return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE EM EAD"
            
        if is_convalida:
            if "INTEGRADO" in norm:
                return "AUTORIZAÇÃO ED. PROFISSIONAL ENSINO MEDIO INTEGRADO CONVALIDAÇÃO DE ESTUDOS"
            return "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE CONVALIDAÇÃO DE ESTUDOS"
            
        if is_articulado:
            return "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE"
        if "CONCOMITANTE" in norm and "SUBSEQ" in norm:
            return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE"
        if "SUBSEQ" in norm:
            return "AUTORIZAÇÃO ED.PROFISSIONAL SUBSEQUENTE"
        if "CONCOMITANTE" in norm:
            return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE"

    if "AUTORIZACAO" in norm and "PROFISSIONAL" in norm:
        return ato_bruto.strip()

    return None


# ==============================================================================
# 2. PARSER DAS 29 PÁGINAS COM CONSOLIDAÇÃO DO MAIS RECENTE POR (MUNICÍPIO + CURSO)
# ==============================================================================
def extrair_dados_do_pdf(conteudo_pdf_bytes, cod):
    global ATOS_REGISTRADOS_GLOBAL

    try:
        reader = PdfReader(io.BytesIO(conteudo_pdf_bytes))
        paginas = [p.extract_text(extraction_mode="layout") or p.extract_text() or "" for p in reader.pages]
        texto_completo = "\n".join(paginas)
    except Exception as e:
        print(f"  ❌ Erro ao ler PDF: {e}")
        return []

    nome_instituicao = f"Instituição Cód. {cod}"
    municipio_sede = "CUIABÁ"

    m_inst = re.search(r"Institui[çc][ãa]o\s*:\s*([^\n\r]+)", texto_completo, re.IGNORECASE)
    if m_inst:
        cand = m_inst.group(1).strip()
        partes = re.split(r"Munic[íi]pio|Mantenedora|CNPJ", cand, flags=re.IGNORECASE)
        if partes and len(partes.strip()) > 3:
            nome_instituicao = partes.strip()

    m_mun = re.search(r"Munic[íi]pio\s*:\s*([^\n\r]+)", texto_completo[:1500], re.IGNORECASE)
    if m_mun:
        cand_m = m_mun.group(1).strip()
        partes_m = re.split(r"CNPJ|Tipo|Data", cand_m, flags=re.IGNORECASE)
        if partes_m and partes_m.strip():
            municipio_sede = partes_m.strip().upper()

    # Fatiamento onde cada ato regulatório começa
    blocos = re.split(r"(?=Ato\s*Regulat[óo]rio\s*:)", texto_completo, flags=re.IGNORECASE)
    linhas_extraidas = []

    for bloco in blocos:
        m_ato = re.search(r"Ato\s*Regulat[óo]rio\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE)
        if not m_ato:
            continue

        partes_ato = re.split(r"Situa[çc][ãa]o", m_ato.group(1).strip(), flags=re.IGNORECASE)
        ato_bruto = partes_ato.strip() if partes_ato else ""
        modalidade = identificar_modalidade(ato_bruto)
        if not modalidade:
            continue

        # Situação (captura o texto cru exatamente como está após Situação:)
        m_sit = re.search(r"Situa[çc][ãa]o\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE)
        situacao = ""
        if m_sit:
            partes_sit = re.split(r"Modelo|Tipo|Data|N[º°\.]", m_sit.group(1).strip(), flags=re.IGNORECASE)
            if partes_sit and partes_sit.strip():
                situacao = partes_sit.strip().strip("*").strip()

        # Modelo de Documento
        m_mod = re.search(r"(?:Modelo|Tipo)\s*de\s*Documento\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE)
        modelo_doc = "ATO DE AUTORIZAÇÃO DE CURSO"
        if m_mod:
            partes_mod = re.split(r"Munic[íi]pio|Data|Nº", m_mod.group(1).strip(), flags=re.IGNORECASE)
            if partes_mod and partes_mod.strip():
                modelo_doc = partes_mod.strip()

        # Município do Curso
        m_mc = re.search(r"Munic[íi]pio do Curso\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE)
        municipio_curso = municipio_sede
        if m_mc:
            partes_mc = re.split(r"Data|Nº|Validade", m_mc.group(1).strip(), flags=re.IGNORECASE)
            if partes_mc and len(partes_mc.strip()) > 2:
                municipio_curso = partes_mc.strip().upper()

        # Nº Documento
        m_num = re.search(r"N[º°\.]?\s*Documento\s*:\s*([0-9\/\-\.A-Za-z]+)", bloco, re.IGNORECASE)
        num_doc = m_num.group(1).strip() if m_num else "S/N"

        # Data de Publicação
        m_pub = re.search(r"Data de Publica[çc][ãa]o\s*:\s*(\d{2}/\d{2}/\d{4})", bloco, re.IGNORECASE)
        data_pub = m_pub.group(1).strip() if m_pub else ""

        # Validade e data de referência
        m_val = re.search(r"Validade\s*:\s*(\d{2}/\d{2}/\d{4})\s*(?:[àaA-Z\s]+)?\s*(\d{2}/\d{2}/\d{4})?", bloco, re.IGNORECASE)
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
        elif data_pub:
            try:
                dt_fim_ref = datetime.strptime(data_pub, "%d/%m/%Y")
            except Exception:
                pass

        # Página da Publicação
        m_pag = re.search(r"P[áa]gina da Publica[çc][ãa]o\s*:\s*([0-9\/\-\sE]+)", bloco, re.IGNORECASE)
        pag_pub = m_pag.group(1).strip() if m_pag else ""

        # Cursos vinculados ao bloco
        cursos = []
        for linha in bloco.splitlines():
            l_norm = normalizar(linha)
            if "TECNICO" in l_norm or "ESPECIALIZA" in l_norm:
                cand_c = re.sub(r"^[>\s\*]+", "", linha.strip()).strip()
                cand_c = re.sub(r"^Ato\s*Regulat[óo]rio\s*:\s*", "", cand_c, flags=re.IGNORECASE).strip()
                partes_limpas = re.split(r"Situa[çc][ãa]o\s*:", cand_c, flags=re.IGNORECASE)
                cand_c = partes_limpas.strip().strip("*").strip()

                if "TECNICO" in normalizar(cand_c) or "ESPECIALIZACAO" in normalizar(cand_c):
                    partes_c = re.split(r">", cand_c)
                    curso_final = partes_c[-1].strip()
                    if "TECNICO" in normalizar(curso_final) or "ESPECIALIZACAO" in normalizar(curso_final):
                        cursos.append(curso_final)

        cursos = list(dict.fromkeys(cursos))
        for c_final in cursos:
            # ==================================================================
            # TRAVA DE SEGURANÇA: BARREIRA CONTRA CONTAMINAÇÃO CADASTRAL
            # ==================================================================
            if num_doc != "S/N" and data_pub:
                chave_ato_global = (normalizar(num_doc), data_pub, normalizar(c_final))
                instituicao_dona = ATOS_REGISTRADOS_GLOBAL.get(chave_ato_global)

                if instituicao_dona is not None and instituicao_dona != cod:
                    print(f"  ⚠️ [TRAVA DE SEGURANÇA] Ato descartado por erro cadastral do SIGEDUCA:")
                    print(f"     Doc nº {num_doc} ({data_pub}) para o curso '{c_final}' pertence originalmente à instituição {instituicao_dona}.")
                    continue
                else:
                    ATOS_REGISTRADOS_GLOBAL[chave_ato_global] = cod

            linhas_extraidas.append({
                "Codigo_Instituicao": cod,
                "Nome_Instituicao": nome_instituicao,
                "Municipio_Curso": municipio_curso,
                "Curso": c_final,
                "Ato_Regulatorio": modalidade,
                "Situacao": situacao,
                "Modelo_Documento": modelo_doc,
                "Numero_Documento": num_doc,
                "Validade": validade,
                "Data_Publicacao": data_pub,
                "Pagina_Publicacao": pag_pub,
                "_dt_fim": dt_fim_ref
            })

    # 3. Consolidação: ato com a DATA DE PUBLICAÇÃO mais recente
    #    para cada combinação de MUNICÍPIO + CURSO.
    consolidados = {}
    for item in linhas_extraidas:
        chave = (normalizar(item["Municipio_Curso"]), normalizar(item["Curso"]))
        try:
            data_item = datetime.strptime(item["Data_Publicacao"], "%d/%m/%Y")
        except (TypeError, ValueError):
            data_item = datetime(1900, 1, 1)

        if chave not in consolidados:
            consolidados[chave] = (data_item, item)
        elif data_item > consolidados[chave]:
            consolidados[chave] = (data_item, item)

    saida = [registro for _, registro in consolidados.values()]
    for s in saida:
        s.pop("_dt_fim", None)

    return saida


# ==============================================================================
# 3. NAVEGAÇÃO E ACIONAMENTO
# ==============================================================================
with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
    )
    page = browser.new_page(accept_downloads=True)

    for i, cod in enumerate(codigos, start=1):
        url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
        print(f"[{i}/{len(codigos)}] Consultando instituição {cod}...")

        try:
            page.goto(url, timeout=35000)
            page.wait_for_load_state("domcontentloaded")
            time.sleep(2)

            botao = page.locator("input[name='BTATOSDAINSTITUICAO']")
            print("  👉 Abrindo aba de Atos da instituição (duplo clique)...")
            botao.click()
            time.sleep(1.5)
            botao.click()
            page.wait_for_timeout(6000)

            btn_pdf = page.locator("input[name*='BTNIMPRIMIR'], input[value*='IMPRIMIR']")
            btn_pdf.wait_for(state="attached", timeout=15000)
            print("  📄 Clicando em IMPRIMIR PDF e capturando relatório...")

            with page.expect_download(timeout=25000) as download_info:
                btn_pdf.click()

            download = download_info.value
            caminho_pdf = download.path()

            conteudo_pdf_bytes = None
            if caminho_pdf and os.path.exists(caminho_pdf):
                with open(caminho_pdf, "rb") as f:
                    conteudo_pdf_bytes = f.read()
                os.remove(caminho_pdf)

            if conteudo_pdf_bytes and len(conteudo_pdf_bytes) > 500 and conteudo_pdf_bytes.startswith(b"%PDF"):
                print(f"  ✅ PDF capturado ({len(conteudo_pdf_bytes)} bytes)!")
                atos = extrair_dados_do_pdf(conteudo_pdf_bytes, cod)
                print(f"  🔍 Atos consolidados e validados: {len(atos)}")

                if atos:
                    print(f"  📡 Enviando {len(atos)} linha(s) para a Planilha Docs...")
                    resp = requests.post(URL_PLANILHA, json={"dados": atos}, timeout=30)
                    print(f"  ⭐ Status do Envio: HTTP {resp.status_code} - Resposta: {resp.text}")
                else:
                    print("  ❌ Nenhum ato técnico atendeu aos filtros.")
            else:
                print("  ❌ Falha: Os bytes do PDF não foram recebidos.")

        except Exception as e_geral:
            print(f"  ❌ Falha no processamento: {e_geral}")

    browser.close()

print("\n🎉 Teste finalizado com sucesso e base blindada!")
