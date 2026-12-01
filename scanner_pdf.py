import asyncio
from datetime import datetime
import io
import os
import re
import unicodedata
import aiohttp
from playwright.async_api import async_playwright
from pypdf import PdfReader


def normalizar(txt):
  if not txt:
    return ''
  return ''.join(
      c
      for c in unicodedata.normalize('NFD', str(txt))
      if unicodedata.category(c) != 'Mn'
  ).upper().strip()


# ==============================================================================
# 1. AS 13 PALAVRAS-CHAVE OBRIGATÓRIAS DE ATOS REGULATÓRIOS
# ==============================================================================
PALAVRAS_CHAVES_ORIGINAIS = [
    'AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE',
    'AUTORIZAÇÃO ED.PROFISSIONAL SUBSEQUENTE',
    'AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE',
    'AUTORIZAÇÃO PARA TURMAS ESPECIAIS',
    'AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE',
    'AUTORIZAÇÃO DA EDUCAÇÃO PROFISSIONAL TECNICA DE NIVEL MÉDIO FORA DE SEDE',
    'AUTORIZAÇÃO CURSO FORA DE SEDE ARTICULADO CONCOMITANTE E SUBSEQUENTE',
    (
        'AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE'
        ' CONVALIDAÇÃO DE ESTUDOS'
    ),
    (
        'AUTORIZAÇÃO CURSO FORA DE SEDE ARTICULADO CONCOMITANTE E SUBSEQUENTE'
        ' CONVALIDAÇÃO DE ESTUDOS'
    ),
    'AUTORIZAÇÃO PARA TURMAS ESPECIAIS CONVALIDAÇÃO DE ESTUDOS',
    (
        'AUTORIZAÇÃO ED. PROFISSIONAL ENSINO MEDIO INTEGRADO CONVALIDAÇÃO DE'
        ' ESTUDOS'
    ),
    'ESPECIALIZAÇÃO TÉCNICA DE NIVEL MÉDIO EAD',
    (
        'AUTORIZAÇÃO DA EDUCAÇÃO PROFISSIONAL TECNICA DE NIVEL MÉDIO FORA DE'
        ' SEDE CONVALIDAÇÃO DE ESTUDOS'
    ),
    (
        'AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE'
        ' EM EAD'
    ),
]

# Tabela normalizada para comparação sem falha de acento ou pontuação
PALAVRAS_NORM = {
    normalizar(re.sub(r'[^A-Z0-9]', '', normalizar(p))): p
    for p in PALAVRAS_CHAVES_ORIGINAIS
}

# URL do Webhook do Google Sheets
URL_PLANILHA = (
    os.environ.get('URL_GOOGLE_PLANILHA')
    or os.environ.get('WEBHOOK_DOCS_URL')
    or ''
)

if not URL_PLANILHA:
  print('⚠️ AVISO: URL_GOOGLE_PLANILHA não identificada nos Secrets.')
else:
  print('🔗 Conexão com Google Planilhas identificada.')

# Carrega os códigos das instituições
arquivos = os.listdir('.')
pdf_codigos = next(
    (
        f
        for f in arquivos
        if f.lower().endswith('.pdf')
        and ('CODIG' in normalizar(f) or 'ESCOL' in normalizar(f))
    ),
    None,
)

if not pdf_codigos:
  pdf_codigos = next(
      (f for f in arquivos if f.lower().endswith('.pdf')), 'albert.pdf'
  )

codigos = []
if os.path.exists(pdf_codigos):
  r = PdfReader(pdf_codigos)
  for pag in r.pages:
    for n in re.findall(r'\b\d{1,5}\b', pag.extract_text() or ''):
      num = int(n)
      if 1 <= num <= 99999:
        codigos.append(num)
  codigos = list(dict.fromkeys(codigos))

print(f'📖 {len(codigos)} instituições na fila de extração.\n')


# ==============================================================================
# 2. PARSER DO ALBERT.PDF (MAPEAMENTO DIRETO DAS 11 COLUNAS)
# ==============================================================================
def extrair_dados_do_pdf(conteudo_pdf_bytes, cod):
  try:
    reader = PdfReader(io.BytesIO(conteudo_pdf_bytes))
    texto_completo = '\n'.join([p.extract_text() or '' for p in reader.pages])
  except Exception:
    return []

  if not texto_completo.strip():
    return []

  # 1. Identifica Nome da Instituição (Coluna B) e Município Sede no cabeçalho da página 1
  nome_instituicao = f'Instituição Cód. {cod}'
  municipio_sede = 'CUIABÁ'

  m_inst = re.search(
      r'Institui[çc][ãa]o\s*:\s*([^\n\r]+)', texto_completo, re.IGNORECASE
  )
  if m_inst:
    cand_nome = m_inst.group(1).strip()
    cand_nome = re.split(
        r'Munic[íi]pio|Mantenedora|CNPJ', cand_nome, flags=re.IGNORECASE
    ).strip()
    if cand_nome and len(cand_nome) > 3:
      nome_instituicao = cand_nome

  m_mun_sede = re.search(
      r'Munic[íi]pio\s*:\s*([^\n\r]+)', texto_completo[:1000], re.IGNORECASE
  )
  if m_mun_sede:
    cand_mun = m_mun_sede.group(1).strip()
    cand_mun = re.split(
        r'CNPJ|Tipo|Data', cand_mun, flags=re.IGNORECASE
    ).strip()
    if cand_mun:
      municipio_sede = cand_mun.upper()

  # 2. Divide os blocos de Ato (Delimitados pela palavra "Ato" ou "Ato Antigo")
  blocos = re.split(r'\n(?=Ato\b|Ato Antigo\b)', texto_completo)
  linhas_extraidas = []

  for bloco in blocos:
    # Captura Ato Regulatório
    m_ato = re.search(
        r'Ato Regulatório\s*:\s*([^\n\r]+)', bloco, re.IGNORECASE
    )
    if not m_ato:
      continue

    ato_reg_bruto = m_ato.group(1).strip()
    ato_reg_bruto = re.split(
        r'Situa[çc][ãa]o', ato_reg_bruto, flags=re.IGNORECASE
    ).strip()

    # Validação do Ato com a lista de palavras-chave
    ato_limpo_comparacao = normalizar(re.sub(r'[^A-Z0-9]', '', ato_reg_bruto))
    ato_oficial_encontrado = None

    for chave_norm, texto_original in PALAVRAS_NORM.items():
      if chave_norm in ato_limpo_comparacao or ato_limpo_comparacao in chave_norm:
        ato_oficial_encontrado = texto_original
        break

    # Se não for uma das modalidades técnicas definidas, descarta o bloco
    if not ato_oficial_encontrado:
      continue

    # Coluna F: Situação
    m_sit = re.search(
        r'Situa[çc][ãa]o\s*:\s*([^\n\r]+)', bloco, re.IGNORECASE
    )
    situacao = 'REGULAR'
    if m_sit:
      sit_cand = m_sit.group(1).strip().upper()
      if 'VENCIDO' in sit_cand:
        situacao = 'VENCIDO'
      elif 'AUTORIZADO' in sit_cand or 'REGULAR' in sit_cand:
        situacao = 'REGULAR'

    # Coluna G: Modelo de Documento
    m_mod = re.search(
        r'Modelo de Documento\s*:\s*([^\n\r]+)', bloco, re.IGNORECASE
    )
    modelo_doc = 'ATO DE AUTORIZAÇÃO DE CURSO'
    if m_mod:
      cand_mod = m_mod.group(1).strip()
      cand_mod = re.split(
          r'Munic[íi]pio|Data|Nº', cand_mod, flags=re.IGNORECASE
      ).strip()
      if cand_mod:
        modelo_doc = cand_mod

    # Coluna C: Município do Curso
    m_mun_c = re.search(
        r'Munic[íi]pio do Curso\s*:\s*([^\n\r]+)', bloco, re.IGNORECASE
    )
    municipio_curso = municipio_sede
    if m_mun_c:
      cand_mc = m_mun_c.group(1).strip()
      cand_mc = re.split(
          r'Data|Nº|Validade', cand_mc, flags=re.IGNORECASE
      ).strip()
      if cand_mc and len(cand_mc) > 2:
        municipio_curso = cand_mc.upper()

    # Coluna H: Nº Documento
    m_num = re.search(
        r'N[º°\.]?\s*Documento\s*:\s*([0-9\/\-\.]+)', bloco, re.IGNORECASE
    )
    num_doc = m_num.group(1).strip() if m_num else 'S/N'

    # Coluna J: Data de Publicação
    m_pub = re.search(
        r'Data de Publica[çc][ãa]o\s*:\s*(\d{2}/\d{2}/\d{4})',
        bloco,
        re.IGNORECASE,
    )
    data_pub = m_pub.group(1).strip() if m_pub else ''

    # Coluna I: Validade
    m_val = re.search(
        r'Validade\s*:\s*(\d{2}/\d{2}/\d{4})\s*(?:[àaA-Z\s]+)?\s*(\d{2}/\d{2}/\d{4})?',
        bloco,
        re.IGNORECASE,
    )
    validade = 'Não especificada'
    dt_fim_ref = datetime(1900, 1, 1)

    if m_val:
      d_ini = m_val.group(1)
      d_fim = m_val.group(2)
      if d_ini and d_fim:
        validade = f'{d_ini} a {d_fim}'
        try:
          dt_fim_ref = datetime.strptime(d_fim, '%d/%m/%Y')
        except Exception:
          pass
      elif d_ini:
        validade = f'Até {d_ini}'
        try:
          dt_fim_ref = datetime.strptime(d_ini, '%d/%m/%Y')
        except Exception:
          pass

    # Coluna K: Pág.
    m_pag = re.search(
        r'P[áa]gina da Publica[çc][ãa]o\s*:\s*([0-9\/\-\s]+)',
        bloco,
        re.IGNORECASE,
    )
    pag_pub = m_pag.group(1).strip() if m_pag else ''

    # Coluna D: Cursos (Varre todos os cursos técnicos autorizados dentro deste bloco)
    cursos_encontrados = []
    linhas_bloco = [l.strip() for l in bloco.splitlines() if l.strip()]

    for idx_l, linha_txt in enumerate(linhas_bloco):
      l_norm = normalizar(linha_txt)
      # Se for curso técnico ou se estiver logo após a linha 'Curso:'
      if (
          'TECNICO EM' in l_norm
          or 'TÉCNICO EM' in l_norm
          or 'ESPECIALIZA' in l_norm
      ):
        # Remove eventuais prefixos de eixos ou setas
        curso_limpo = re.split(r'>', linha_txt)[-1].strip()
        cursos_encontrados.append(curso_limpo)

    cursos_encontrados = list(dict.fromkeys(cursos_encontrados))

    # Se não achou na busca estrita de linha, tenta pelo rótulo 'Curso:'
    if not cursos_encontrados:
      m_curso_rot = re.search(
          r'Curso\s*:\s*([^\n\r]+)', bloco, flags=re.IGNORECASE
      )
      if m_curso_rot:
        cand_c = m_curso_rot.group(1).strip()
        if (
            'TECNICO' in normalizar(cand_c)
            or 'PROFISSIONAL' in normalizar(cand_c)
        ):
          cursos_encontrados.append(re.split(r'>', cand_c)[-1].strip())

    # Se não houver curso técnico, não grava
    if not cursos_encontrados:
      continue

    # Para cada curso técnico identificado, gera um registro
    for curso_final in cursos_encontrados:
      linhas_extraidas.append({
          'Codigo_Instituicao': cod,
          'Nome_Instituicao': nome_instituicao,
          'Municipio_Curso': municipio_curso,
          'Curso': curso_final,
          'Ato_Regulatorio': ato_oficial_encontrado,
          'Situacao': situacao,
          'Modelo_Documento': modelo_doc,
          'Numero_Documento': num_doc,
          'Validade': validade,
          'Data_Publicacao': data_pub,
          'Pagina_Publicacao': pag_pub,
          '_dt_fim': dt_fim_ref,
      })

  # 3. Consolidação: Mantém apenas o ato mais recente por (Município + Curso)
  consolidados = {}
  for item in linhas_extraidas:
    chave = f"{normalizar(item['Municipio_Curso'])}_{normalizar(item['Curso'])}"
    if chave not in consolidados:
      consolidados[chave] = item
    else:
      if item['_dt_fim'] > consolidados[chave]['_dt_fim']:
        consolidados[chave] = item

  saida = list(consolidados.values())
  for s in saida:
    s.pop('_dt_fim', None)

  return saida


# ==============================================================================
# 3. NAVEGAÇÃO E TRANSMISSÃO PARA A PLANILHA (SEM ARQUIVOS NO DISCO)
# ==============================================================================
async def processar_escola(sem, context, cod, idx, total, session_http):
  async with sem:
    url = f'http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}'
    print(f'[{idx}/{total}] Verificando cód. {cod}...')

    page = await context.new_page()

    # Otimização: ignora imagens e fontes pesadas
    await page.route(
        '**/*',
        lambda route: (
            route.abort()
            if route.request.resource_type in ['image', 'font', 'media']
            else route.continue_()
        ),
    )

    try:
      await page.goto(url, timeout=25000)
      await page.wait_for_load_state('domcontentloaded')

      # Aguarda a renderização do botão de atos
      btn_atos = page.locator("input[name='BTATOSDAINSTITUICAO']")
      try:
        await btn_atos.wait_for(state='attached', timeout=8000)
      except Exception:
        await page.close()
        return

      # Dispara a abertura da aba de atos
      await btn_atos.click(force=True)
      await asyncio.sleep(0.6)
      await btn_atos.click(force=True)

      # Aguarda a montagem do botão de impressão
      seletor_btn_pdf = "input[value='IMPRIMIR PDF'], input[name*='BTNIMPRIMIR']"
      try:
        await page.wait_for_selector(
            seletor_btn_pdf, state='attached', timeout=9000
        )
      except Exception:
        await page.close()
        return

      # Captura o download do PDF em fluxo de memória
      conteudo_pdf_bytes = None
      try:
        async with page.expect_download(timeout=10000) as download_info:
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
        caminho_temp = await download.path()
        if caminho_temp and os.path.exists(caminho_temp):
          with open(caminho_temp, 'rb') as f:
            conteudo_pdf_bytes = f.read()
          # Exclui o arquivo temporário do sistema de arquivos
          os.remove(caminho_temp)
      except Exception:
        pass

      await page.close()

      # Extração dos dados
      if (
          conteudo_pdf_bytes
          and len(conteudo_pdf_bytes) > 1000
          and conteudo_pdf_bytes.startswith(b'%PDF')
      ):
        atos = extrair_dados_do_pdf(conteudo_pdf_bytes, cod)

        # Se houver atos técnicos, despacha imediatamente para a planilha
        if atos and URL_PLANILHA and session_http:
          payload = {
              'instituicao': cod,
              'escola': atos['Nome_Instituicao'],
              'dados': atos,
          }
          try:
            async with session_http.post(
                URL_PLANILHA,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
              if resp.status == 200:
                print(
                    f"  ⭐ [Cód. {cod} - {atos['Nome_Instituicao']}]: {len(atos)}"
                    " curso(s) gravado(s) na Planilha Docs!"
                )
          except Exception as e_post:
            print(f'  ⚠️ Falha no envio do cód. {cod}: {e_post}')

    except Exception:
      await page.close()


# ==============================================================================
# 4. EXECUÇÃO PARALELA (6 NAVEGADORES)
# ==============================================================================
async def main():
  sem = asyncio.Semaphore(6)

  async with async_playwright() as p:
    browser = await p.chromium.launch(
        headless=True,
        args=['--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu'],
    )
    context = await browser.new_context(accept_downloads=True)

    async with aiohttp.ClientSession() as session_http:
      total = len(codigos)
      tarefas = [
          processar_escola(sem, context, cod, idx, total, session_http)
          for idx, cod in enumerate(codigos, start=1)
      ]
      await asyncio.gather(*tarefas)

    await browser.close()


if __name__ == '__main__':
  asyncio.run(main())
  print('\n🎉 Varredura concluída! Todos os dados enviados para a planilha.')
