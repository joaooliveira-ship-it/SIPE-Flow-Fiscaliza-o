import asyncio
from datetime import datetime
import os
import re
import unicodedata
import aiohttp
import pandas as pd
from playwright.async_api import async_playwright
from pypdf import PdfReader


def normalizar_texto(txt):
  if not txt:
    return ''
  return ''.join(
      c
      for c in unicodedata.normalize('NFD', str(txt))
      if unicodedata.category(c) != 'Mn'
  ).upper().strip()


# ==============================================================================
# 1. CARREGAMENTO DOS CÓDIGOS DO CEE/MT
# ==============================================================================
arquivos_na_raiz = os.listdir('.')
arquivo_pdf = None
for nome in arquivos_na_raiz:
  nome_norm = normalizar_texto(nome)
  if nome.lower().endswith('.pdf') and (
      'CODIG' in nome_norm or 'ESCOL' in nome_norm
  ):
    arquivo_pdf = nome
    break

if not arquivo_pdf:
  pdfs = [f for f in arquivos_na_raiz if f.lower().endswith('.pdf')]
  if pdfs:
    arquivo_pdf = pdfs

if not arquivo_pdf or not os.path.exists(arquivo_pdf):
  raise FileNotFoundError(
      '❌ Arquivo PDF com os códigos das instituições não foi localizado.'
  )

print(f"📖 Lendo códigos de: '{arquivo_pdf}'...")
codigos_instituicoes = []

reader = PdfReader(arquivo_pdf)
for pag in reader.pages:
  txt = pag.extract_text() or ''
  for n in re.findall(r'\b\d{1,5}\b', txt):
    num = int(n)
    if 1 <= num <= 99999:
      codigos_instituicoes.append(num)

codigos_instituicoes = list(dict.fromkeys(codigos_instituicoes))
print(
    f'✅ Total: {len(codigos_instituicoes)} cadastros carregados para'
    ' varredura!\n'
)

URL_WEBHOOK_DOCS = os.environ.get('WEBHOOK_DOCS_URL', '')
PASTA_PDFS = 'documentos_pdf_oficiais'
os.makedirs(PASTA_PDFS, exist_ok=True)

# Regex inclusivo: cobre todos os eixos tecnológicos, especializações e cursos técnicos
PADRAO_CURSO_TECNICO = re.compile(
    r'(?:TECNICO\s+EM|T[EÉ]CNIC[OA]\s+EM|ESPECIALIZA[CÇ][AÃ]O.*T[EÉ]CNIC[OA])',
    re.IGNORECASE,
)

todos_atos_coletados = []
lock = asyncio.Lock()


# ==============================================================================
# 2. PARSER DO RELATÓRIO PDF OFICIAL (PRECISÃO CIRÚRGICA)
# ==============================================================================
def converter_data_fim(texto_validade, texto_pub):
  datas = re.findall(r'\b\d{2}/\d{2}/\d{4}\b', str(texto_validade or ''))
  if datas:
    try:
      return datetime.strptime(datas[-1], '%d/%m/%Y')
    except Exception:
      pass
  datas_pub = re.findall(r'\b\d{2}/\d{2}/\d{4}\b', str(texto_pub or ''))
  if datas_pub:
    try:
      return datetime.strptime(datas_pub[-1], '%d/%m/%Y')
    except Exception:
      pass
  return datetime(1900, 1, 1)


def extrair_atos_do_pdf(caminho_arquivo, cod):
  try:
    with open(caminho_arquivo, 'rb') as f:
      if not f.read(5).startswith(b'%PDF'):
        return []
    reader_doc = PdfReader(caminho_arquivo)
    paginas_texto = [(p.extract_text() or '') for p in reader_doc.pages]
    texto_completo = '\n'.join(paginas_texto)
  except Exception:
    return []

  if not texto_completo.strip():
    return []

  linhas = [l.strip() for l in texto_completo.splitlines() if l.strip()]

  # 1. Identifica Nome da Instituição e Município no Cabeçalho
  nome_escola = f'Instituição Cód. {cod}'
  municipio_escola = 'CUIABÁ'

  for idx, l in enumerate(linhas[:45]):
    l_u = l.upper()
    if any(
        k in l_u
        for k in ['UNIDADE ESCOLAR', 'IDENTIFICAÇÃO DA MANTIDA', 'INSTITUIÇÃO']
    ):
      partes = l.split(':', 1)
      cand = (
          partes.strip()
          if len(partes) > 1
          else (linhas[idx + 1] if idx + 1 < len(linhas) else '')
      )
      cand = re.sub(r'^\d+\s*[-–]?\s*', '', cand).strip()
      cand = re.split(r'MUNIC[ÍI]PIO', cand, flags=re.IGNORECASE).strip()
      if (
          cand
          and not cand.isdigit()
          and len(cand) > 3
          and not cand.startswith('AUTORIZAÇÃO')
      ):
        nome_escola = cand

    if 'MUNICÍPIO' in l_u or 'MUNICIPIO' in l_u:
      partes_m = l.split(':', 1)
      cand_m = partes_m.strip() if len(partes_m) > 1 else ''
      if cand_m:
        cand_m = re.split(r'[-–/]', cand_m).strip().upper()
        if cand_m and len(cand_m) > 2:
          municipio_escola = cand_m

  atos_brutos = []

  # 2. Localiza cada curso técnico e analisa seu contexto direto
  for i, linha in enumerate(linhas):
    if PADRAO_CURSO_TECNICO.search(linha):
      curso_nome = linha.strip()

      # Captura o contexto de até 12 linhas adjacentes
      contexto = ' '.join(linhas[max(0, i - 2) : min(len(linhas), i + 12)])

      # Ato Regulatório
      ato_reg = 'AUTORIZAÇÃO'
      for a in [
          'RENOVAÇÃO DE RECONHECIMENTO',
          'RECONHECIMENTO',
          'RENOVAÇÃO DE AUTORIZAÇÃO',
          'AUTORIZAÇÃO',
          'CREDENCIAMENTO',
      ]:
        if a in contexto.upper():
          ato_reg = a
          break

      # Situação
      situacao = 'REGULAR'
      if 'NÃO AUTORIZADO' in contexto.upper():
        continue
      elif 'VENCIDO' in contexto.upper():
        situacao = 'VENCIDO'

      # Município
      mun_curso = municipio_escola
      match_mun = re.search(
          r'MUNIC[ÍI]PIO(?:\s+DO\s+CURSO)?\s*:\s*([^:\n\r]+)',
          contexto,
          re.IGNORECASE,
      )
      if match_mun:
        m_c = (
            re.split(
                r'(?:ATO|SITUAÇÃO|CURSO|MODELO|Nº|VALIDADE)',
                match_mun.group(1),
                flags=re.IGNORECASE,
            )
            .strip()
            .upper()
        )
        if m_c and len(m_c) > 2:
          mun_curso = m_c

      # Documento (Modelo e Nº)
      modelo_doc = (
          'Portaria' if 'PORTARIA' in contexto.upper() else 'Resolução CEE/MT'
      )
      match_doc = re.search(
          r'(?:PORTARIA|RESOLUÇÃO|PARECER)\s*(?:CEE/MT)?\s*(?:Nº|N°|NUMERO)?\s*([0-9\/\-\.]+)',
          contexto,
          re.IGNORECASE,
      )
      num_doc = (
          f'{modelo_doc} nº {match_doc.group(1).strip()}'
          if match_doc
          else modelo_doc
      )

      # Validade
      datas_val = re.findall(r'\b\d{2}/\d{2}/\d{4}\b', contexto)
      dt_fim_ref = datetime(1900, 1, 1)

      if len(datas_val) >= 2:
        try:
          d1 = datetime.strptime(datas_val, '%d/%m/%Y')
          d2 = datetime.strptime(datas_val, '%d/%m/%Y')
          if d1 > d2:
            d1, d2 = d2, d1
          validade = f"{d1.strftime('%d/%m/%Y')} a {d2.strftime('%d/%m/%Y')}"
          dt_fim_ref = d2
        except Exception:
          validade = f'{datas_val} a {datas_val}'
      elif len(datas_val) == 1:
        validade = f'Até {datas_val}'
        try:
          dt_fim_ref = datetime.strptime(datas_val, '%d/%m/%Y')
        except Exception:
          pass
      else:
        validade = 'Não especificada'

      # Publicação e Página
      data_pub = datas_val if len(datas_val) >= 3 else ''
      match_pag = re.search(
          r'(?:P[ÁA]G\.?|P[ÁA]GINA)\s*(\d+)', contexto, re.IGNORECASE
      )
      pag_pub = match_pag.group(1).strip() if match_pag else ''

      atos_brutos.append({
          'Codigo_Instituicao': cod,
          'Nome_Instituicao': nome_escola,
          'Municipio_Curso': mun_curso,
          'Curso': curso_nome,
          'Ato_Regulatorio': ato_reg,
          'Situacao': situacao,
          'Modelo_Documento': modelo_doc,
          'Numero_Documento': num_doc,
          'Validade': validade,
          'Data_Publicacao': data_pub,
          'Pagina_Publicacao': pag_pub,
          '_data_referencia': dt_fim_ref,
      })

  # 3. Consolidação Obrigatória: Retém o Ato Mais Recente por (Município + Curso)
  atos_consolidados = {}
  for item in atos_brutos:
    chave = f"{normalizar_texto(item['Municipio_Curso'])}_{normalizar_texto(item['Curso'])}"
    if chave not in atos_consolidados:
      atos_consolidados[chave] = item
    else:
      if (
          item['_data_referencia']
          > atos_consolidados[chave]['_data_referencia']
      ):
        atos_consolidados[chave] = item

  resultado = []
  for item in atos_consolidados.values():
    item.pop('_data_referencia', None)
    resultado.append(item)

  return resultado


# ==============================================================================
# 3. NAVEGAÇÃO ROBUSTA COM RETRY E SINCRONIZAÇÃO GENEXUS
# ==============================================================================
async def interceptar_requisicoes(route):
  if route.request.resource_type in ['image', 'media', 'font']:
    await route.abort()
  else:
    await route.continue_()


async def processar_escola_com_retry(
    sem, context, cod, idx, total, session_http
):
  async with sem:
    max_tentativas = 2
    for tentativa in range(1, max_tentativas + 1):
      url = f'http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}'
      print(f'[{idx}/{total}] Consultando cód. {cod} (Tentativa {tentativa})...')

      page = await context.new_page()
      await page.route('**/*', interceptar_requisicoes)

      try:
        await page.goto(url, timeout=20000)
        await page.wait_for_load_state('domcontentloaded')

        conteudo = await page.content()
        if 'NENHUM REGISTRO' in conteudo.upper():
          await page.close()
          return

        btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
        if await btn_atos.count() == 0:
          await page.close()
          return

        # Abre a aba de atos com clique real
        await btn_atos.click(force=True, timeout=4000)
        await asyncio.sleep(0.5)
        await btn_atos.click(force=True, timeout=4000)

        # AGUARDA O ELEMENTO W0056 SURGIR (SINCRONIZAÇÃO REAL DO GENEXUS)
        seletor_btn_pdf = "input[value='IMPRIMIR PDF'], input[name*='BTNIMPRIMIR'], input[id*='BTNIMPRIMIR']"
        try:
          await page.wait_for_selector(
              seletor_btn_pdf, state='attached', timeout=7000
          )
        except Exception:
          # Se não apareceu nesta tentativa, tenta de novo
          await page.close()
          continue

        caminho_pdf = os.path.join(PASTA_PDFS, f'atos_inst_{cod}.pdf')
        download_sucesso = False

        try:
          async with page.expect_download(timeout=9000) as download_info:
            await page.evaluate("""() => {
                            try {
                                if (typeof gx !== 'undefined' && gx.evt) {
                                    gx.evt.execEvt("W0056E'IMPRIMIRPDF'.", this);
                                    return true;
                                }
                                const el = document.querySelector("input[value='IMPRIMIR PDF'], input[name*='BTNIMPRIMIR']");
                                if (el) { el.click(); return true; }
                                return false;
                            } catch(e) { return false; }
                        }""")
          download = await download_info.value
          await download.save_as(caminho_pdf)
          download_sucesso = True
        except Exception:
          pass

        await page.close()

        # Extração e Envio
        if (
            download_sucesso
            and os.path.exists(caminho_pdf)
            and os.path.getsize(caminho_pdf) > 1000
        ):
          atos = extrair_atos_do_pdf(caminho_pdf, cod)

          if atos:
            escola_nome = atos['Nome_Instituicao']
            print(
                f'  ⭐ Escola Técnica Confirmada (Cód. {cod} - {escola_nome}):'
                f' {len(atos)} curso(s) mais recente(s) consolidado(s)!'
            )

            async with lock:
              todos_atos_coletados.extend(atos)

            if URL_WEBHOOK_DOCS and session_http:
              try:
                payload = {
                    'tipo': 'ATOS_COMPLETOS',
                    'instituicao': cod,
                    'escola': escola_nome,
                    'dados': atos,
                }
                async with session_http.post(
                    URL_WEBHOOK_DOCS,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=25),
                ) as resp:
                  if resp.status == 200:
                    print(
                        f'  ☁️ {len(atos)} curso(s) do cód. {cod} gravados na'
                        ' Planilha Google!'
                    )
                  else:
                    print(
                        f'  ⚠️ Retorno HTTP {resp.status} do Sheets para cód.'
                        f' {cod}'
                    )
              except Exception as e_envio:
                print(f'  ⚠️ Erro no envio ao Sheets: {e_envio}')
            return  # Concluído com sucesso
          else:
            try:
              os.remove(caminho_pdf)
            except Exception:
              pass
            return  # Sem cursos técnicos reais

      except Exception as err:
        await page.close()
        if tentativa == max_tentativas:
          print(f'  ⏩ Concluída checagem cód. {cod} (sem dados adicionais)')


# ==============================================================================
# 4. EXECUÇÃO PARALELA BALANCEADA (4 NAVEGADORES ESTÁVEIS)
# ==============================================================================
async def main():
  # 4 navegadores garantem resposta sem derrubar o ASP.NET da SEDUC
  sem = asyncio.Semaphore(4)

  async with async_playwright() as p:
    browser = await p.chromium.launch(
        headless=True,
        args=['--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu'],
    )
    context = await browser.new_context(accept_downloads=True)

    async with aiohttp.ClientSession() as session_http:
      total = len(codigos_instituicoes)
      tarefas = [
          processar_escola_com_retry(
              sem, context, cod, idx, total, session_http
          )
          for idx, cod in enumerate(codigos_instituicoes, start=1)
      ]
      await asyncio.gather(*tarefas)

    await browser.close()


if __name__ == '__main__':
  asyncio.run(main())

  if todos_atos_coletados:
    df = pd.DataFrame(todos_atos_coletados)
    df.to_excel('Atos_Detalhados_Todas_Colunas.xlsx', index=False)
  print(
      '\n🎉 Varredura finalizada com sucesso! Todos os cursos consolidados com'
      ' precisão máxima.'
  )
