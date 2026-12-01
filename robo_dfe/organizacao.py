# -*- coding: utf-8 -*-
"""Onde cada documento vai parar. A raiz é a mesma do robô de NFS-e: <cliente>/NFE/<AAAA>/<MM-AAAA>/ — o mês é o da
EMISSÃO (ou o do evento). Dentro do mês:

  Entradas/NF-e/Autorizadas | Canceladas | Denegadas       NF-e em que a empresa é DESTINATÁRIA
  Entradas/NF-e/Resumos sem XML completo                   resNFe: falta a manifestação para baixar a nota
  Saídas/NF-e/Autorizadas | Canceladas | Denegadas         NF-e que a própria empresa emitiu (quando distribuídas)
  Outras NF-e/Transportadora | Terceiro                    a empresa só aparece como transportadora ou autorizada
  CT-e/Tomados | Emitidos | Outros participantes/…         CT-e e CT-e OS (Tomados = a empresa paga o frete)
  Eventos/NF-e | CT-e                                      cancelamentos, cartas de correção, manifestações

O nome do arquivo leva quem está do outro lado, o número e a CHAVE (é por ela que o fiscal procura). Nada é
sobrescrito com conteúdo diferente: um arquivo igual vira "já estava"; um diferente com o mesmo nome ganha " (2)"."""
from __future__ import annotations

import os
import re
from pathlib import Path

from .modelos import Documento
from .util import nome_seguro, pasta_da_competencia

PASTA_SITUACAO_NFE = {'autorizada': 'Autorizadas', 'cancelada': 'Canceladas', 'denegada': 'Denegadas'}
PASTA_SITUACAO_CTE = {'autorizada': 'Autorizados', 'cancelada': 'Cancelados', 'denegada': 'Denegados'}
PASTA_PAPEL_NFE = {'entrada': ('Entradas', 'NF-e'), 'saida': ('Saídas', 'NF-e'),
                   'transporte': ('Outras NF-e', 'Transportadora'), 'terceiro': ('Outras NF-e', 'Terceiro')}
PASTA_PAPEL_CTE = {'tomador': 'Tomados', 'emitente': 'Emitidos', 'participante': 'Outros participantes',
                   'terceiro': 'Outros participantes'}
PASTA_RESUMOS = 'Resumos sem XML completo'


def subpasta(doc: Documento) -> Path:
    """Caminho relativo à pasta do mês."""
    if doc.tipo in ('evento_nfe', 'resumo_evento'):
        return Path('Eventos') / 'NF-e'
    if doc.tipo == 'evento_cte':
        return Path('Eventos') / 'CT-e'
    if doc.tipo == 'cte':
        return (Path('CT-e') / PASTA_PAPEL_CTE.get(doc.papel, 'Outros participantes')
                / PASTA_SITUACAO_CTE.get(doc.situacao, 'Autorizados'))
    raiz, sub = PASTA_PAPEL_NFE.get(doc.papel, PASTA_PAPEL_NFE['terceiro'])
    if doc.tipo == 'resumo_nfe':
        return Path(raiz) / sub / PASTA_RESUMOS
    return Path(raiz) / sub / PASTA_SITUACAO_NFE.get(doc.situacao, 'Autorizadas')


def nome_do_arquivo(doc: Documento) -> str:
    if doc.eh_evento:
        desc = nome_seguro(doc.descricao_evento or 'evento', 40)
        return f'{doc.tipo_evento} {desc} - {doc.chave}-{doc.sequencia_evento or "1"}.xml'
    if doc.tipo == 'cte':
        return f'{nome_seguro(doc.emitente_nome or doc.emitente_cnpj, 40)} - CT {doc.numero} - {doc.chave}.xml'
    if doc.papel == 'saida':
        outro = doc.destinatario_nome or doc.destinatario_cnpj
    else:
        outro = doc.emitente_nome or doc.emitente_cnpj
    return f'{nome_seguro(outro, 40)} - NF {doc.numero} - {doc.chave}.xml'


def caminho_longo(p: Path) -> Path:
    """No Windows, caminho com mais de 240 caracteres (pasta de rede funda + nome com a chave de 44 dígitos) passa
    do limite clássico de 260; o prefixo \\\\?\\ libera até ~32 mil. Nos outros sistemas, nada muda."""
    if os.name != 'nt':
        return p
    texto_ = str(p.absolute())
    if len(texto_) < 240 or texto_.startswith('\\\\?\\'):
        return p
    return Path('\\\\?\\UNC\\' + texto_[2:]) if texto_.startswith('\\\\') else Path('\\\\?\\' + texto_)


def gravar_sem_sobrescrever(destino: Path, conteudo: str) -> tuple[Path, bool]:
    """(caminho gravado, novo?) — igual byte a byte = não grava de novo; diferente = ganha ' (2)', ' (3)'…"""
    caminho_longo(destino.parent).mkdir(parents=True, exist_ok=True)
    dados = conteudo.encode('utf-8')
    candidato, n = destino, 1
    while caminho_longo(candidato).exists():
        if caminho_longo(candidato).read_bytes() == dados:
            return candidato, False
        n += 1
        candidato = destino.with_name(f'{destino.stem} ({n}){destino.suffix}')
    tmp = caminho_longo(candidato.with_name(candidato.name + '.tmp'))
    tmp.write_bytes(dados)                                                 # grava inteiro e só então troca:
    tmp.replace(caminho_longo(candidato))                                  # queda no meio não deixa XML pela metade
    return candidato, True


def salvar(doc: Documento, pasta_cliente: Path) -> Path:
    """Grava o documento na pasta do mês dele. Quando chega o XML completo de uma NF-e, o resumo dela é apagado
    (o robô só apaga o que ele mesmo gravou na pasta de resumos)."""
    if not re.fullmatch(r'\d{44}', doc.chave or ''):
        raise ValueError(f'chave de acesso inválida: {doc.chave!r}')         # vira quarentena, com aviso
    if doc.competencia is None:
        raise ValueError('documento sem data de emissão')
    pasta_mes = pasta_da_competencia(pasta_cliente, doc.competencia)
    caminho, _novo = gravar_sem_sobrescrever(pasta_mes / subpasta(doc) / nome_do_arquivo(doc), doc.xml)
    if doc.tipo == 'nfe':
        pasta_resumos = caminho_longo(pasta_mes / subpasta(doc).parent / PASTA_RESUMOS)
        for resumo in (pasta_resumos.glob(f'*{doc.chave}.xml') if pasta_resumos.is_dir() else []):
            caminho_longo(resumo).unlink()
    return caminho


def mover_para_canceladas(pasta_cliente: Path, chave: str) -> list[Path]:
    """O evento de cancelamento pode chegar depois da nota já gravada em Autorizadas/: move para Canceladas/."""
    movidos = []
    raiz = caminho_longo(pasta_cliente / 'NFE')
    if not raiz.is_dir():
        return movidos
    for arq in raiz.rglob(f'*{chave}.xml'):
        pasta = arq.parent.name
        destino_nome = {'Autorizadas': 'Canceladas', 'Autorizados': 'Cancelados'}.get(pasta)
        if destino_nome and 'Eventos' not in arq.parts:
            destino = caminho_longo(arq.parent.parent / destino_nome / arq.name)
            destino.parent.mkdir(parents=True, exist_ok=True)
            if destino.exists():
                caminho_longo(arq).unlink()
            else:
                caminho_longo(arq).replace(destino)
            movidos.append(destino)
    return movidos
