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

# Leitura dos códigos do arquivo TXT
nome_arquivo_txt = "CÓDIGOS QUE IMPORTAM.txt"
codigos = []
if os.path.exists(nome_arquivo_txt):
    with open(nome_arquivo_txt, "r", encoding="utf-8", errors="ignore") as f:
        for linha in f:
            for n in re.findall(r"\b\d+\b", linha):
                cod = int(n)
                if cod not in codigos:
                    codigos.append(cod)
else:
    ID_INSTITUICAO_TESTE = 96
    codigos = [ID_INSTITUICAO_TESTE]

print(
    f"🚀 Rodando extração direta: {len(codigos)} instituições selecionadas para atualização.\n",
    flush=True,
)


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
    try:
        reader = PdfReader(io.BytesIO(conteudo_pdf_bytes))
        paginas = [p.extract_text(extraction_mode="layout") or p.extract_text() or "" for p in reader.pages]
        texto_completo = "\n".join(paginas)
    except Exception as e:
        print(f"  ❌ Erro ao ler PDF: {e}", flush=True)
        return []

    nome_instituicao = f"Instituição Cód. {cod}"
    municipio_sede = "CUIABÁ"

    linhas_pdf = texto_completo.splitlines()
    idx_inst = None
    for i, l in enumerate(linhas_pdf):
        if re.search(r"Institui[çc][ãa]o\s*:", l, re.IGNORECASE):
            idx_inst = i
            break

    if idx_inst is not None:
        # 1. Pega o pedaço da Linha 1 (antes de Município ou CNPJ)
        l1 = linhas_pdf[idx_inst]
        cand1 = re.sub(r"^.*?Institui[çc][ãa]o\s*:\s*", "", l1, flags=re.IGNORECASE)
        cand1 = re.split(r"Munic[íi]pio|CNPJ|Tipo\s+de\s+Ensino|Data|Mantenedora", cand1, flags=re.IGNORECASE)[0].strip()

        # 2. Verifica se a Linha 2 é continuação (E NÃO A MANTENEDORA)
        cand2 = ""
        if idx_inst + 1 < len(linhas_pdf):
            l2 = linhas_pdf[idx_inst + 1]
            # Se a linha 2 começar com Mantenedora ou outro campo, NÃO pega!
            if not re.search(r"^\s*(?:Mantenedora|Ato\s*Regulat[óo]rio|Curso|Situa[çc][ãa]o|Modelo|Tipo|Data)\s*:", l2, re.IGNORECASE):
                # Pega apenas a coluna esquerda da linha 2, antes do CNPJ ou Município
                partes_l2 = re.split(r"CNPJ|Munic[íi]pio|Tipo\s+de\s+Ensino|Data|Mantenedora", l2, flags=re.IGNORECASE)
                cand2 = partes_l2[0].strip()

        # 3. Recomposição inteligente:
        if cand2:
            if cand1.endswith("PROFISSIONA") and (cand2.startswith("L ") or cand2 == "L"):
                nome_bruto = cand1 + cand2
            else:
                nome_bruto = f"{cand1} {cand2}"
        else:
            if cand1.endswith("PROFISSIONA"):
                cand1 = cand1 + "L"
            nome_bruto = cand1

        nome_limpo = re.sub(r"\s+", " ", nome_bruto).strip(" -–:")
        if len(nome_limpo) > 3:
            nome_instituicao = nome_limpo

    print(f"  🏛️ Instituição Oficial: {nome_instituicao}", flush=True)

    m_mun = re.search(r"Munic[íi]pio\s*:\s*([^\n\r]+)", texto_completo[:1500], re.IGNORECASE)
    if m_mun:
        cand_m = m_mun.group(1).strip()
        partes_m = re.split(r"CNPJ|Tipo|Data", cand_m, flags=re.IGNORECASE)
        if partes_m and partes_m[0].strip():
            municipio_sede = partes_m[0].strip().upper()

    # Fatiamento onde cada ato regulatório começa
    blocos = re.split(r"(?=Ato\s*Regulat[óo]rio\s*:)", texto_completo, flags=re.IGNORECASE)
    linhas_extraidas = []

    for bloco in blocos:
        m_ato = re.search(r"Ato\s*Regulat[óo]rio\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE)
        if not m_ato:
            continue

        partes_ato = re.split(r"Situa[çc][ãa]o", m_ato.group(1).strip(), flags=re.IGNORECASE)
        ato_bruto = partes_ato[0].strip() if partes_ato else ""
        modalidade = identificar_modalidade(ato_bruto)
        if not modalidade:
            continue

        # Situação (captura o texto cru exatamente como está após Situação:)
        m_sit = re.search(r"Situa[çc][ãa]o\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE)
        situacao = ""
        if m_sit:
            partes_sit = re.split(r"Modelo|Tipo|Data|N[º°\.]", m_sit.group(1).strip(), flags=re.IGNORECASE)
            if partes_sit and partes_sit[0].strip():
                situacao = partes_sit[0].strip().strip("*").strip()

        # Modelo de Documento
        m_mod = re.search(r"(?:Modelo|Tipo)\s*de\s*Documento\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE)
        modelo_doc = "ATO DE AUTORIZAÇÃO DE CURSO"
        if m_mod:
            partes_mod = re.split(r"Munic[íi]pio|Data|Nº", m_mod.group(1).strip(), flags=re.IGNORECASE)
            if partes_mod and partes_mod[0].strip():
                modelo_doc = partes_mod[0].strip()

        # Município do Curso
        m_mc = re.search(r"Munic[íi]pio do Curso\s*:\s*([^\n\r]+)", bloco, re.IGNORECASE)
        municipio_curso = municipio_sede
        if m_mc:
            partes_mc = re.split(r"Data|Nº|Validade", m_mc.group(1).strip(), flags=re.IGNORECASE)
            if partes_mc and len(partes_mc[0].strip()) > 2:
                municipio_curso = partes_mc[0].strip().upper()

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
                cand_c = partes_limpas[0].strip().strip("*").strip()

                if "TECNICO" in normalizar(cand_c) or "ESPECIALIZACAO" in normalizar(cand_c):
                    partes_c = re.split(r">", cand_c)
                    curso_final = partes_c[-1].strip()
                    if "TECNICO" in normalizar(curso_final) or "ESPECIALIZACAO" in normalizar(curso_final):
                        cursos.append(curso_final)

        cursos = list(dict.fromkeys(cursos))
        for c_final in cursos:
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
        elif data_item > consolidados[chave][0]:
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

    for i, cod in enumerate(codigos, start=1):
        url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
        print(f"[{i}/{len(codigos)}] Consultando instituição {cod}...")

        page = browser.new_page(accept_downloads=True)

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
            if btn_pdf.count() == 0 or not btn_pdf.first.is_visible():
                print("  ℹ️ Instituição sem atos cadastrados/impressão. Pulando...")
                continue

            print("  📄 Clicando em IMPRIMIR PDF e capturando relatório...")

            conteudo_pdf_bytes = None
            try:
                with page.expect_download(timeout=25000) as download_info:
                    btn_pdf.first.click()

                download = download_info.value
                caminho_pdf = download.path()

                if caminho_pdf and os.path.exists(caminho_pdf):
                    with open(caminho_pdf, "rb") as f:
                        conteudo_pdf_bytes = f.read()
                    os.remove(caminho_pdf)
            except Exception:
                print("  ⚠️ Download não disparado pelo sistema da SEDUC.")

            if conteudo_pdf_bytes and len(conteudo_pdf_bytes) > 500 and conteudo_pdf_bytes.startswith(b"%PDF"):
                print(f"  ✅ PDF capturado ({len(conteudo_pdf_bytes)} bytes)!")
                atos = extrair_dados_do_pdf(conteudo_pdf_bytes, cod)
                print(f"  🔍 Atos consolidados e validados: {len(atos)}")

                if atos:
                    print(f"  📡 Enviando {len(atos)} linha(s) para a Planilha Docs...")
                    payload = {"dados": atos}
                    resp = requests.post(URL_PLANILHA, json=payload, timeout=30)
                    print(f"  ⭐ Status do Envio: HTTP {resp.status_code} - Resposta: {resp.text}")
                else:
                    print("  ❌ Nenhum ato técnico atendeu aos filtros.")
            else:
                print("  ❌ Falha: Os bytes do PDF não foram recebidos.")

        except Exception as e_geral:
            print(f"  ❌ Falha no processamento: {e_geral}")

        finally:
            page.close()

    browser.close()

print("\n🎉 Teste finalizado com sucesso!")
