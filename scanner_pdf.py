import io
import os
import re
import time
import unicodedata
from datetime import datetime
from bs4 import BeautifulSoup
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

# Leitura dos códigos (suporta variável de ambiente CODIGO_ESCOLA ou o arquivo TXT)
cod_env = (os.environ.get("CODIGO_ESCOLA") or "").strip()
nome_arquivo_txt = "CÓDIGOS QUE IMPORTAM.txt"
codigos = []

if cod_env and cod_env.upper() != "TODAS":
    for n in re.findall(r"\b\d+\b", cod_env):
        cod = int(n)
        if cod not in codigos:
            codigos.append(cod)
elif os.path.exists(nome_arquivo_txt):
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
# 2. PARSER DO RELATÓRIO PDF COM O NOME EXATO CAPTURADO DA PÁGINA
# ==============================================================================
def extrair_dados_do_pdf(conteudo_pdf_bytes, cod, nome_instituicao_web):
    try:
        reader = PdfReader(io.BytesIO(conteudo_pdf_bytes))
        paginas = [p.extract_text(extraction_mode="layout") or p.extract_text() or "" for p in reader.pages]
        texto_completo = "\n".join(paginas)
    except Exception as e:
        print(f"  ❌ Erro ao ler PDF: {e}", flush=True)
        return []

    # Nome 100% oficial vindo da página HTML (modelo A25.txt)
    nome_instituicao = nome_instituicao_web if (nome_instituicao_web and len(nome_instituicao_web) > 3) else f"Instituição Cód. {cod}"
    municipio_sede = "CUIABÁ"

    m_mun = re.search(r"Munic[íi]pio\s*:\s*([^;\n\r]+)", texto_completo[:1500], re.IGNORECASE)
    if m_mun:
        cand_m = m_mun.group(1).strip()
        partes_m = re.split(r"CNPJ|Tipo|Data|Mantenedora", cand_m, flags=re.IGNORECASE)
        if partes_m and partes_m[0].strip():
            municipio_sede = partes_m[0].strip().upper()

    # Fatiamento onde cada ato regulatório começa
    blocos = re.split(r"(?=Ato\s*Regulat[óo]rio\s*:)", texto_completo, flags=re.IGNORECASE)
    linhas_extraidas = []

    for bloco in blocos:
        m_ato = re.search(r"Ato\s*Regulat[óo]rio\s*:\s*([^;\n\r]+)", bloco, re.IGNORECASE)
        if not m_ato:
            continue

        partes_ato = re.split(r"Situa[çc][ãa]o", m_ato.group(1).strip(), flags=re.IGNORECASE)
        ato_bruto = partes_ato[0].strip() if partes_ato else ""
        modalidade = identificar_modalidade(ato_bruto)
        if not modalidade:
            continue

        # Situação
        m_sit = re.search(r"Situa[çc][ãa]o\s*:\s*([^;\n\r]+)", bloco, re.IGNORECASE)
        situacao = ""
        if m_sit:
            partes_sit = re.split(r"Modelo|Tipo|Data|N[º°\.]", m_sit.group(1).strip(), flags=re.IGNORECASE)
            if partes_sit and partes_sit[0].strip():
                situacao = partes_sit[0].strip().strip("*").strip()

        # Modelo de Documento
        m_mod = re.search(r"(?:Modelo|Tipo)\s*de\s*Documento\s*:\s*([^;\n\r]+)", bloco, re.IGNORECASE)
        modelo_doc = "ATO DE AUTORIZAÇÃO DE CURSO"
        if m_mod:
            partes_mod = re.split(r"Munic[íi]pio|Data|Nº", m_mod.group(1).strip(), flags=re.IGNORECASE)
            if partes_mod and partes_mod[0].strip():
                modelo_doc = partes_mod[0].strip()

        # Município do Curso
        m_mc = re.search(r"Munic[íi]pio do Curso\s*:\s*([^;\n\r]+)", bloco, re.IGNORECASE)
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

    # Consolidação inteligente por (MUNICÍPIO + CURSO):
    # - Separa atos principais (AUTORIZADO, VENCIDO, etc.) de atos NÃO AUTORIZADO.
    # - Um ato NÃO AUTORIZADO nunca substitui um ato principal (vigente ou vencido).
    # - Se houver ato NÃO AUTORIZADO mais recente que o principal (tentativa de extensão/renovação),
    #   ambos são enviados para que o NÃO AUTORIZADO seja registrado em uma nova linha na planilha.
    principais = {}
    nao_autorizados = {}

    for item in linhas_extraidas:
        chave = (normalizar(item["Municipio_Curso"]), normalizar(item["Curso"]))
        try:
            data_item = datetime.strptime(item["Data_Publicacao"], "%d/%m/%Y")
        except (TypeError, ValueError):
            data_item = datetime(1900, 1, 1)

        sit_norm = normalizar(item.get("Situacao", ""))
        eh_nao_autorizado = "NAO AUTORIZADO" in sit_norm
        destino = nao_autorizados if eh_nao_autorizado else principais

        if chave not in destino:
            destino[chave] = (data_item, item["_dt_fim"], item)
        else:
            dt_atual, dt_fim_atual, _ = destino[chave]
            if (data_item, item["_dt_fim"]) > (dt_atual, dt_fim_atual):
                destino[chave] = (data_item, item["_dt_fim"], item)

    saida = []
    todas_chaves = list(dict.fromkeys(list(principais.keys()) + list(nao_autorizados.keys())))

    for chave in todas_chaves:
        if chave in principais:
            dt_p, _, reg_p = principais[chave]
            saida.append(reg_p)
            if chave in nao_autorizados:
                dt_na, _, reg_na = nao_autorizados[chave]
                # Mantém o NÃO AUTORIZADO em nova linha se for mais recente (ou mesma data) que o principal
                if dt_na >= dt_p:
                    saida.append(reg_na)
        elif chave in nao_autorizados:
            # Curso novo que só possui ato NÃO AUTORIZADO
            _, _, reg_na = nao_autorizados[chave]
            saida.append(reg_na)

    for s in saida:
        s.pop("_dt_fim", None)

    return saida


# ==============================================================================
# 3. NAVEGAÇÃO E ACIONAMENTO COM RECONEXÃO AUTOMÁTICA (2 TENTATIVAS) E DISFARCE REAL
# ==============================================================================
with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        args=[
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-blink-features=AutomationControlled"
        ]
    )

    context = browser.new_context(
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        viewport={"width": 1366, "height": 768},
        accept_downloads=True
    )

    for i, cod in enumerate(codigos, start=1):
        url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
        print(f"[{i}/{len(codigos)}] Consultando instituição {cod}...", flush=True)

        sucesso_nav = False
        page = None

        for tentativa in range(1, 3):
            page = context.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                time.sleep(2)

                botao = page.locator("input[name='BTATOSDAINSTITUICAO']")
                botao.wait_for(state="attached", timeout=15000)

                print(f"  👉 Abrindo aba de Atos da instituição (duplo clique) [tentativa {tentativa}/2]...", flush=True)
                botao.click(force=True)
                time.sleep(1.5)
                botao.click(force=True)
                page.wait_for_timeout(6000)

                sucesso_nav = True
                break
            except Exception as e_retry:
                page.close()
                if tentativa < 2:
                    print(f"  ⚠️ Tentativa {tentativa} falhou para escola {cod} ({e_retry}). Re-tentando em 3s...", flush=True)
                    time.sleep(3)
                else:
                    print(f"  ❌ Falha após 2 tentativas na navegação da instituição {cod}: {e_retry}", flush=True)

        if not sucesso_nav:
            continue

        try:
            # 🏛️ CAPTURA DO NOME DA INSTITUIÇÃO BASEADA EXATAMENTE NO MODELO A25.txt
            nome_instituicao_web = ""
            try:
                soup_inicial = BeautifulSoup(page.content(), 'html.parser')
                linhas_geral = [linha.strip() for linha in soup_inicial.get_text(separator=' \n ').splitlines() if linha.strip()]
                for idx, l in enumerate(linhas_geral):
                    if "UNIDADE ESCOLAR" in l.upper() or "IDENTIFICAÇÃO DA MANTIDA" in l.upper() or "INSTITUIÇÃO:" in l.upper():
                        cands = []
                        if ":" in l:
                            cands.append(l.split(":", 1)[-1].strip())
                        for off in [1, 2]:
                            if idx + off < len(linhas_geral):
                                cands.append(linhas_geral[idx + off].strip())
                        for c in cands:
                            c_limpo = re.sub(r"^\d+\s*[-–]?\s*", "", c).strip()
                            partes_limpas = re.split(
                                r"MUNIC[ÍI]PIO|CNPJ|MANTENEDORA\s*:",
                                c_limpo,
                                flags=re.IGNORECASE,
                            )
                            c_limpo = (
                                partes_limpas[0].strip() if partes_limpas else ""
                            )
                            if (
                                c_limpo
                                and not c_limpo.isdigit()
                                and len(c_limpo) > 3
                            ):
                                nome_instituicao_web = c_limpo
                                break
                        if nome_instituicao_web:
                            break
            except Exception as e_web:
                print(f"  ⚠️ Aviso ao ler nome na tela: {e_web}", flush=True)

            if not nome_instituicao_web:
                nome_instituicao_web = f"Instituição Cód. {cod}"

            print(
                f"  🏛️ Nome Oficial Extraído da Página: {nome_instituicao_web}",
                flush=True,
            )

            btn_pdf = page.locator("input[name*='BTNIMPRIMIR'], input[value*='IMPRIMIR']")
            if btn_pdf.count() == 0 or not btn_pdf.first.is_visible():
                print("  ℹ️ Instituição sem atos cadastrados/impressão. Pulando...", flush=True)
                page.close()
                continue

            print("  📄 Clicando em IMPRIMIR PDF e capturando relatório...", flush=True)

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
                print("  ⚠️ Download não disparado pelo sistema da SEDUC.", flush=True)

            if conteudo_pdf_bytes and len(conteudo_pdf_bytes) > 500 and conteudo_pdf_bytes.startswith(b"%PDF"):
                print(f"  ✅ PDF capturado ({len(conteudo_pdf_bytes)} bytes)!", flush=True)
                
                atos = extrair_dados_do_pdf(conteudo_pdf_bytes, cod, nome_instituicao_web)
                print(f"  🔍 Atos consolidados e validados: {len(atos)}", flush=True)

                if atos:
                    print(f"  📡 Enviando {len(atos)} linha(s) para a Planilha Docs...", flush=True)
                    payload = {"dados": atos}
                    resp = requests.post(URL_PLANILHA, json=payload, timeout=30)
                    print(f"  ⭐ Status do Envio: HTTP {resp.status_code} - Resposta: {resp.text}", flush=True)
                else:
                    print("  ❌ Nenhum ato técnico atendeu aos filtros.", flush=True)
            else:
                print("  ❌ Falha: Os bytes do PDF não foram recebidos.", flush=True)

        except Exception as e_geral:
            print(f"  ❌ Falha no processamento: {e_geral}", flush=True)

        finally:
            page.close()

    context.close()
    browser.close()

print("\n🎉 Teste finalizado com sucesso!", flush=True)
