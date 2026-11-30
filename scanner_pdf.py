import os
import re
import time
import requests
import pdfplumber
import pandas as pd
from playwright.sync_api import sync_playwright

# ==============================================================================
# LISTA OFICIAL DE CÓDIGOS EXTRAÍDOS DE "CÓDIGOS SIPE ESCOLAS.pdf"
# ==============================================================================
CODIGOS_INSTITUICOES = [
    96, 120, 143, 158, 397, 420, 585, 586, 656, 1062, 1794, 1942, 1981, 2121, 
    2126, 2143, 2154, 2323, 2356, 2389, 2415, 2493, 2617, 2714, 2743, 2774, 
    2801, 2817, 3186, 3202, 3348, 3365, 3368, 3526, 3655, 3664, 3849, 3926, 
    4058, 4120, 4236, 4355, 4415, 4429, 4551, 4585, 4604, 4631, 4684, 4768, 
    4785, 4821, 4822, 4848, 4888, 5007, 5070, 5077, 5137, 5180, 5209, 5322, 
    5351, 5356, 126, 138, 151, 152, 159, 187, 193, 249, 256, 274, 318, 329, 
    339, 340, 365, 381, 385, 390, 410, 422, 455, 475, 552, 613, 620, 655, 
    670, 671, 672, 688, 727, 751, 760, 840, 878, 880, 885, 897, 902, 911, 
    988, 1010, 1018, 1022, 1028, 1029, 1045, 1050, 1061, 1089, 1090, 1091, 
    1094, 1095, 1097, 1113, 1130, 1156, 1201, 1224, 1243, 1267, 1285, 1334, 
    1434, 1460, 1463, 1471, 1476, 1478, 1484, 1485, 1488, 1489, 1494, 1495, 
    1496, 1500, 1501, 1503, 1507, 1508, 1510, 1511, 1512, 1513, 1515, 1517, 
    1518, 1522, 1523, 1524, 1525, 1526, 1528, 1529, 1590, 1602, 1603, 1604, 
    1605, 1606, 1607, 1614, 1651, 1665, 1668, 1669, 1670, 1671, 1672, 1673, 
    1681, 1688, 1700, 1716, 1753, 1757, 1763, 1773, 1784, 1792, 1815, 1826, 
    1831, 1988, 2088, 2090, 2113, 2136, 2137, 2155, 2157, 2164, 2166, 2181, 
    2294, 2295, 2324, 2325, 2328, 2329, 2330, 2331, 2332, 2333, 2334, 2335, 
    2336, 2338, 2342, 2343, 2345, 2346, 2347, 2348, 2349, 2350, 2351, 2355, 
    2362, 2365, 2372, 2373, 2375, 2387, 2388, 2390, 2402, 2411, 2448, 2469, 
    2477, 2484, 2490, 2500, 2539, 2560, 2561, 2563, 2564, 2565, 2566, 2576, 
    2579, 2581, 2584, 2585, 2595, 2597, 2599, 2600, 2608, 2623, 2624, 2625, 
    2672, 2677, 2686, 2695, 2697, 2717, 2718, 2719, 2722, 2723, 2724, 2725, 
    2726, 2728, 2734, 2746, 2747, 2748, 2760, 2765, 2766, 2770, 2778, 2780, 
    2781, 2782, 2785, 2790, 2818, 2820, 2831, 2838, 2839, 2844, 2850, 2862, 
    2906, 2908, 2928, 2929, 2967, 2983, 2995, 3006, 3026, 3048, 3077, 3087, 
    3174, 3209, 3266, 3281, 3319, 3328, 3331, 3332, 3339, 3361, 3381, 3420, 
    3422, 3426, 3447, 3462, 3463, 3472, 3476, 3490, 3493, 3502, 3504, 3510, 
    3511, 3521, 3528, 3534, 3542, 3546, 3547, 3562, 3570, 3584, 3593, 3597, 
    3610, 3611, 3614, 3616, 3617, 3621, 3626, 3629, 3634, 3637, 3639, 3646, 
    3652, 3657, 3658, 3662, 3675, 3678, 3679, 3700, 3730, 3737, 3754, 3769, 
    3781, 3810, 3817, 3825, 3829, 3833, 3834, 3837, 3843, 3846, 3861, 3863, 
    3905, 3913, 3914, 3931, 3936, 3939, 3943, 3958, 3960, 3999, 4055, 4068, 
    4069, 4079, 4089, 4111, 4112, 4129, 4137, 4145, 4147, 4148, 4170, 4205, 
    4217, 4218, 4231, 4245, 4249, 4305, 4335, 4337, 4343, 4354, 4365, 4366, 
    4367, 4372, 4440, 4441, 4445, 4447, 4456, 4465, 4469, 4477, 4479, 4482, 
    4508, 4518, 4519, 4537, 4539, 4561, 4566, 4577, 4590, 4638, 4641, 4647, 
    4664, 4667, 4691, 4697, 4721, 4747, 4754, 4772, 4777, 4781, 4811, 4844, 
    4853, 4859, 4861, 4863, 4864, 4870, 4881, 4883, 4885, 4893, 4932, 4936, 
    4948, 4958, 4979, 4981, 4985, 4987, 4990, 4998, 5011, 5014, 5042, 5062, 
    5067, 5072, 5086, 5103, 5120, 5129, 5131, 5139, 5142, 5174, 5191, 5206, 
    5216, 5242, 5251, 5257, 5263, 5270, 5305, 5314, 5318, 5328, 5337, 5340, 
    5343, 5349, 5357, 5381, 5383
]

# Remove duplicidades preservando a ordem
CODIGOS_INSTITUICOES = list(dict.fromkeys(CODIGOS_INSTITUICOES))

URL_WEBHOOK_DOCS = os.environ.get("WEBHOOK_DOCS_URL", "")

PASTA_PDFS = "documentos_pdf_oficiais"
os.makedirs(PASTA_PDFS, exist_ok=True)

dados_finais = []

print(f"🚀 Iniciando Varredura Oficial de PDFs do CEE-MT em {len(CODIGOS_INSTITUICOES)} instituições catalogadas...\n")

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
            page.goto(url, timeout=40000)
            page.wait_for_load_state("domcontentloaded")
            time.sleep(2)

            # Aciona a aba de Atos da Instituição (duplo clique para carregar a sessão)
            btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
            btn_atos.click()
            time.sleep(1.5)
            btn_atos.click()
            page.wait_for_timeout(3500)

            # Localiza o botão oficial "IMPRIMIR PDF"
            btn_pdf = page.locator("input[value='IMPRIMIR PDF'], input[name*='BTIMPRIMIR'], input[id*='BTIMPRIMIR']")
            caminho_pdf = os.path.join(PASTA_PDFS, f"atos_oficiais_inst_{cod}.pdf")

            # Dispara e captura o download do PDF oficial
            try:
                with page.expect_download(timeout=15000) as download_info:
                    btn_pdf.first.click()
                download = download_info.value
                download.save_as(caminho_pdf)
                print(f"  ✅ PDF Oficial capturado: {caminho_pdf}")
            except Exception:
                with context.expect_page(timeout=15000) as new_page_info:
                    btn_pdf.first.click()
                pdf_page = new_page_info.value
                pdf_page.wait_for_load_state("networkidle")
                with open(caminho_pdf, "wb") as f:
                    f.write(pdf_page.content().encode('utf-8'))
                pdf_page.close()

            # LEITURA E FILTRAGEM RIGOROSA DO PDF
            if os.path.exists(caminho_pdf) and os.path.getsize(caminho_pdf) > 1000:
                with pdfplumber.open(caminho_pdf) as pdf:
                    for num_pag, pag in enumerate(pdf.pages, start=1):
                        texto = pag.extract_text() or ""
                        
                        # FILTRO DE ENSINO TÉCNICO: Apenas se tiver relação com cursos técnicos
                        if not any(termo in texto.upper() for termo in ["TÉCNICO", "TECNICO", "HABILITAÇÃO PROFISSIONAL", "EDUCAÇÃO PROFISSIONAL"]):
                            continue

                        linhas = [l.strip() for l in texto.splitlines() if l.strip()]
                        for l in linhas:
                            # Ignora cabeçalhos genéricos
                            if any(t in l.upper() for t in ["CONSELHO ESTADUAL DE EDUCAÇÃO", "SISTEMA INTEGRADO", "RELATÓRIO DE ATOS"]):
                                continue
                            
                            dados_finais.append({
                                "codigo_instituicao": cod,
                                "pagina_pdf": num_pag,
                                "conteudo_oficial_pdf": l
                            })
                print(f"  ✓ Extração documental concluída para cód. {cod}.")
            else:
                print(f"  ℹ️ Sem atos disponíveis ou PDF não emitido para cód. {cod}.")

        except Exception as erro:
            print(f"  ⚠️ Pulo ou falha no código {cod}: {erro}")

    browser.close()

# ENVIO PARA O GOOGLE SHEETS ONLINE
if dados_finais:
    # 1. Salva backup em Excel no GitHub
    df = pd.DataFrame(dados_finais)
    df.to_excel("Atos_Extraidos_Direto_Do_PDF.xlsx", index=False)
    
    # 2. Despacha para a planilha Google online
    if URL_WEBHOOK_DOCS and URL_WEBHOOK_DOCS.startswith("http"):
        print("\n☁️ Enviando censo oficial de atos para a Planilha Google online...")
        try:
            payload = {
                "total_registros": len(dados_finais),
                "atos": dados_finais
            }
            res = requests.post(URL_WEBHOOK_DOCS, json=payload, timeout=120)
            print(f"✅ Resposta da Planilha: {res.text}")
        except Exception as e_envio:
            print(f"❌ Erro ao enviar para a Planilha: {e_envio}")
    else:
        print("\nℹ️ WEBHOOK_DOCS_URL não configurado. Dados salvos localmente em Excel.")
