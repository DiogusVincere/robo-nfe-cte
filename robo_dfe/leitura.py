# -*- coding: utf-8 -*-
"""Leitura dos documentos distribuídos pela SEFAZ (docZip) → Documento, com o PAPEL da empresa em cada um.

O que chega pela distribuição (NT 2014.002 da NF-e e a equivalente do CT-e), pelo nome do elemento raiz:
  NF-e: nfeProc (XML completo + protocolo), resNFe (resumo, quando a empresa é destinatária e ainda não manifestou),
        procEventoNFe (evento completo), resEvento (resumo de evento)
  CT-e: cteProc / cteOSProc (CT-e e CT-e OS completos), procEventoCTe (evento)
Valores ficam em Decimal, como estão no XML. Nada é calculado aqui."""
from __future__ import annotations

import base64
import gzip
from decimal import Decimal
from typing import Optional


from .modelos import Documento
from .util import data_de, decimal, digitos, filho, grupo, ler_xml, nome_local, texto, texto_filho

# Eventos que tiram a nota de circulação
CANCELAMENTO_NFE = {'110111': 'cancelamento', '110112': 'cancelamento por substituição'}
CANCELAMENTO_CTE = {'110111': 'cancelamento'}
# protNFe/infProt cStat → situação
SITUACAO_POR_CSTAT = {'100': 'autorizada', '150': 'autorizada', '110': 'denegada', '301': 'denegada',
                      '302': 'denegada', '303': 'denegada', '101': 'cancelada', '151': 'cancelada',
                      '155': 'cancelada'}
# resNFe/cSitNFe
SITUACAO_DO_RESUMO = {'1': 'autorizada', '2': 'denegada', '3': 'cancelada'}
# CT-e: toma3/toma (ou toma no CT-e OS) → quem é o tomador
TOMADOR_CTE = {'0': 'remetente', '1': 'expedidor', '2': 'recebedor', '3': 'destinatario'}
GRUPO_DO_PARTICIPANTE = {'remetente': 'rem', 'expedidor': 'exped', 'recebedor': 'receb', 'destinatario': 'dest'}


def decodificar_doczip(b64: str) -> str:
    """docZip: o XML compactado em gzip e codificado em base64."""
    bruto = base64.b64decode(b64)
    if bruto[:2] == b'\x1f\x8b':
        bruto = gzip.decompress(bruto)
    return bruto.decode('utf-8', errors='replace')


def _cnpj_ou_cpf(el) -> str:
    return digitos(texto_filho(el, 'CNPJ') or texto_filho(el, 'CPF') or '')


def _chave_do_id(el, prefixo: str) -> str:
    ident = (el.get('Id') if el is not None else '') or ''
    return ident[len(prefixo):] if ident.startswith(prefixo) else ''


def _opcional(el, nome: str) -> Optional[Decimal]:
    v = texto(el, nome)
    return decimal(v) if v is not None else None


def ler_nfe(raiz, nsu: int, xml: str, schema: str) -> Documento:
    inf = grupo(raiz, 'infNFe')
    ide, emit, dest = filho(inf, 'ide'), filho(inf, 'emit'), filho(inf, 'dest')
    tot = grupo(inf, 'ICMSTot')
    ibscbs = grupo(inf, 'IBSCBSTot')
    prot = grupo(raiz, 'infProt')
    chave = texto(prot, 'chNFe') or _chave_do_id(inf, 'NFe')
    cstat = texto(prot, 'cStat') or '100'
    return Documento(
        tipo='nfe', nsu=nsu, chave=chave, xml=xml, schema=schema,
        modelo=texto_filho(ide, 'mod') or '', serie=texto_filho(ide, 'serie') or '',
        numero=texto_filho(ide, 'nNF') or '',
        emissao=data_de(texto_filho(ide, 'dhEmi') or texto_filho(ide, 'dEmi')),
        emitente_cnpj=_cnpj_ou_cpf(emit), emitente_nome=texto_filho(emit, 'xNome') or '',
        destinatario_cnpj=_cnpj_ou_cpf(dest), destinatario_nome=texto_filho(dest, 'xNome') or '',
        valor=decimal(texto(tot, 'vNF')), valor_icms=decimal(texto(tot, 'vICMS')),
        valor_ibs=_opcional(ibscbs, 'vIBS') if ibscbs is not None else None,
        valor_cbs=_opcional(ibscbs, 'vCBS') if ibscbs is not None else None,
        tipo_operacao=texto_filho(ide, 'tpNF') or '',
        situacao=SITUACAO_POR_CSTAT.get(cstat, f'cStat {cstat}'),
        protocolo=texto(prot, 'nProt') or '',
        participantes={'transportador': _cnpj_ou_cpf(grupo(inf, 'transporta'))})


def partes_da_chave(chave: str) -> dict:
    """cUF(2) AAMM(4) CNPJ(14) mod(2) série(3) nº(9) tpEmis(1) código(8) DV(1) — o resumo não traz nº nem série."""
    if len(chave) != 44 or not chave.isdigit():
        return {}
    return {'uf': chave[:2], 'cnpj': chave[6:20], 'modelo': chave[20:22], 'serie': str(int(chave[22:25])),
            'numero': str(int(chave[25:34]))}


def ler_resumo_nfe(raiz, nsu: int, xml: str, schema: str) -> Documento:
    chave = texto_filho(raiz, 'chNFe') or ''
    partes = partes_da_chave(chave)
    return Documento(
        tipo='resumo_nfe', nsu=nsu, chave=chave, xml=xml, schema=schema, modelo=partes.get('modelo', '55'),
        serie=partes.get('serie', ''), numero=partes.get('numero', ''),
        emissao=data_de(texto_filho(raiz, 'dhEmi')), emitente_cnpj=_cnpj_ou_cpf(raiz),
        emitente_nome=texto_filho(raiz, 'xNome') or '', valor=decimal(texto_filho(raiz, 'vNF')),
        tipo_operacao=texto_filho(raiz, 'tpNF') or '',
        situacao=SITUACAO_DO_RESUMO.get(texto_filho(raiz, 'cSitNFe') or '1', 'autorizada'),
        protocolo=texto_filho(raiz, 'nProt') or '')


def ler_evento(raiz, nsu: int, xml: str, schema: str, tipo: str) -> Documento:
    """procEventoNFe, resEvento ou procEventoCTe. A data do documento é a do evento."""
    inf = grupo(raiz, 'infEvento') if tipo != 'resumo_evento' else raiz
    ret = grupo(raiz, 'retEvento')                      # (elemento lxml sem filhos vale False: comparar com None)
    chave = texto(inf, 'chNFe') or texto(inf, 'chCTe') or ''
    return Documento(
        tipo=tipo, nsu=nsu, chave=chave, xml=xml, schema=schema, modelo=chave[20:22] if len(chave) == 44 else '',
        emissao=data_de(texto(inf, 'dhEvento')), emitente_cnpj=_cnpj_ou_cpf(inf),
        tipo_evento=texto(inf, 'tpEvento') or '', sequencia_evento=texto(inf, 'nSeqEvento') or '',
        descricao_evento=texto(inf, 'descEvento') or texto(inf, 'xEvento') or '',
        protocolo=texto(ret if ret is not None else raiz, 'nProt') or '')


def _tomador_cte(inf) -> tuple[str, str, str]:
    """(papel do tomador, CNPJ/CPF do tomador, nome do tomador). CT-e: ide/toma3/toma (0..3) ou ide/toma4 (outro, com CNPJ próprio).
    CT-e OS: infCte/toma, com CNPJ próprio."""
    ide = filho(inf, 'ide')
    toma3 = filho(ide, 'toma3')
    if toma3 is not None:
        quem = TOMADOR_CTE.get(texto_filho(toma3, 'toma') or '', '')
        grupo_ = filho(inf, GRUPO_DO_PARTICIPANTE.get(quem, '')) if quem else None
        return quem, _cnpj_ou_cpf(grupo_), texto_filho(grupo_, 'xNome') or ''
    for el in (filho(ide, 'toma4'), filho(inf, 'toma')):
        if el is not None:
            return 'outro', _cnpj_ou_cpf(el), texto_filho(el, 'xNome') or ''
    return '', '', ''


def ler_cte(raiz, nsu: int, xml: str, schema: str) -> Documento:
    inf = grupo(raiz, 'infCte')
    ide, emit = filho(inf, 'ide'), filho(inf, 'emit')
    prot = grupo(raiz, 'infProt')
    _quem, cnpj_tomador, nome_tomador = _tomador_cte(inf)
    participantes = {nome: _cnpj_ou_cpf(filho(inf, tag)) for nome, tag in GRUPO_DO_PARTICIPANTE.items()}
    participantes = {k: v for k, v in participantes.items() if v}
    cstat = texto(prot, 'cStat') or '100'
    return Documento(
        tipo='cte', nsu=nsu, chave=texto(prot, 'chCTe') or _chave_do_id(inf, 'CTe'), xml=xml, schema=schema,
        modelo=texto_filho(ide, 'mod') or '', serie=texto_filho(ide, 'serie') or '',
        numero=texto_filho(ide, 'nCT') or '', emissao=data_de(texto_filho(ide, 'dhEmi')),
        emitente_cnpj=_cnpj_ou_cpf(emit), emitente_nome=texto_filho(emit, 'xNome') or '',
        destinatario_cnpj=cnpj_tomador, destinatario_nome=nome_tomador,
        valor=decimal(texto(grupo(inf, 'vPrest'), 'vTPrest')), valor_icms=decimal(texto(grupo(inf, 'imp'), 'vICMS')),
        cfop=texto_filho(ide, 'CFOP') or '', situacao=SITUACAO_POR_CSTAT.get(cstat, f'cStat {cstat}'),
        protocolo=texto(prot, 'nProt') or '', participantes=participantes)


LEITORES = {
    'nfeProc': lambda r, n, x, s: ler_nfe(r, n, x, s),
    'resNFe': lambda r, n, x, s: ler_resumo_nfe(r, n, x, s),
    'procEventoNFe': lambda r, n, x, s: ler_evento(r, n, x, s, 'evento_nfe'),
    'resEvento': lambda r, n, x, s: ler_evento(r, n, x, s, 'resumo_evento'),
    'cteProc': lambda r, n, x, s: ler_cte(r, n, x, s),
    'cteOSProc': lambda r, n, x, s: ler_cte(r, n, x, s),
    'procEventoCTe': lambda r, n, x, s: ler_evento(r, n, x, s, 'evento_cte'),
}


def ler_documento(xml: str, nsu: int = 0, schema: str = '', cnpj_empresa: str = '') -> Documento:
    """Lê qualquer documento distribuído. Levanta ValueError para um tipo desconhecido (o chamador decide)."""
    raiz = ler_xml(xml.encode('utf-8'))
    leitor = LEITORES.get(nome_local(raiz))
    if leitor is None:
        raise ValueError(f'documento de tipo desconhecido: <{nome_local(raiz)}> (schema {schema or "?"})')
    doc = leitor(raiz, nsu, xml, schema)
    if cnpj_empresa:
        doc.papel = papel_de(doc, cnpj_empresa)
    return doc


def papel_de(doc: Documento, cnpj_empresa: str) -> str:
    cnpj = digitos(cnpj_empresa)
    if doc.tipo in ('cte',):
        if doc.destinatario_cnpj == cnpj:
            return 'tomador'
        if doc.emitente_cnpj == cnpj:
            return 'emitente'
        return 'participante' if cnpj in doc.participantes.values() else 'terceiro'
    if doc.eh_evento:
        return 'evento'
    if doc.emitente_cnpj == cnpj:
        # NF-e de ENTRADA emitida pela própria empresa (tpNF 0: compra de produtor rural, de pessoa física,
        # devolução recebida…) é entrada, não saída
        return 'entrada' if doc.tipo_operacao == '0' else 'saida'
    if doc.tipo == 'resumo_nfe' or doc.destinatario_cnpj == cnpj:
        return 'entrada'                                # o resumo só é distribuído ao destinatário
    if doc.participantes.get('transportador') == cnpj:
        return 'transporte'
    return 'terceiro'


def cancelamentos(docs: list[Documento]) -> dict[str, str]:
    """{chave: tipo de cancelamento} dos eventos de cancelamento entre os documentos."""
    saida = {}
    for d in docs:
        if d.tipo in ('evento_nfe', 'resumo_evento') and d.tipo_evento in CANCELAMENTO_NFE:
            saida[d.chave] = CANCELAMENTO_NFE[d.tipo_evento]
        elif d.tipo == 'evento_cte' and d.tipo_evento in CANCELAMENTO_CTE:
            saida[d.chave] = CANCELAMENTO_CTE[d.tipo_evento]
    return saida
