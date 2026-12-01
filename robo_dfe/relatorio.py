# -*- coding: utf-8 -*-
"""Relatório Excel por responsável, com três abas:

  Empresas    o resumo da execução por empresa, com a situação do certificado e as pendências
  Documentos  um documento por linha: tipo, papel, número, chave, emitente, tomador/destinatário, valores, situação
  Pendências  NF-e que chegaram só como resumo e ainda não têm o XML completo (em todas as execuções), e o que fazer"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Optional

from .estado import Estado

COLUNAS_EMPRESAS = ['Código', 'Empresa', 'CNPJ', 'NF-e novas', 'Resumos novos', 'CT-e novos', 'Eventos',
                    'Canceladas', 'Ciências registradas', 'Baixadas pela chave', 'Resumos sem XML (total)',
                    'Certificado A1', 'Avisos', 'Erros']
COLUNAS_DOCUMENTOS = ['Código', 'Tipo', 'Papel', 'Modelo', 'Série', 'Número', 'Chave', 'Emissão', 'Emitente',
                      'CNPJ emitente', 'Destinatário / tomador', 'CNPJ dest./tomador', 'Valor', 'ICMS', 'IBS', 'CBS',
                      'CFOP (CT-e)', 'Evento', 'Situação', 'NSU', 'Arquivo']
COLUNAS_PENDENCIAS = ['Código', 'Empresa', 'Chave', 'Número', 'Emitente', 'CNPJ emitente', 'Emissão', 'Valor',
                      'Ciência registrada em', 'Tentativas de download', 'O que fazer']
PAPEL = {'entrada': 'entrada', 'saida': 'saída', 'transporte': 'transportadora', 'terceiro': 'terceiro',
         'tomador': 'tomador', 'emitente': 'emitente', 'participante': 'participante', 'evento': 'evento'}


def _num(v: Optional[Decimal]):
    return float(v) if v is not None else None


def gerar_relatorio(resultados: list, estado: Estado, destino: Path) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    emp = wb.active
    emp.title = 'Empresas'
    emp.append(COLUNAS_EMPRESAS)
    docs = wb.create_sheet('Documentos')
    docs.append(COLUNAS_DOCUMENTOS)
    pend = wb.create_sheet('Pendências')
    pend.append(COLUNAS_PENDENCIAS)
    for r in resultados:
        e = r.empresa
        emp.append([e.codigo, e.razao, e.cnpj, r.nfe, r.resumos, r.cte, r.eventos, r.canceladas, r.ciencias,
                    r.baixadas_por_chave, r.pendentes, r.certificado, ' | '.join(r.avisos), ' | '.join(r.erros)])
        for d, caminho in r.documentos:
            evento = f'{d.tipo_evento} {d.descricao_evento}'.strip() if d.eh_evento else ''
            docs.append([e.codigo, d.rotulo, PAPEL.get(d.papel, d.papel), d.modelo, d.serie, d.numero, d.chave,
                         d.emissao.strftime('%d/%m/%Y') if d.emissao else '', d.emitente_nome, d.emitente_cnpj,
                         d.destinatario_nome, d.destinatario_cnpj, _num(d.valor) if not d.eh_evento else None,
                         _num(d.valor_icms) if not d.eh_evento else None, _num(d.valor_ibs), _num(d.valor_cbs),
                         d.cfop, evento, d.situacao if not d.eh_evento else '', d.nsu,
                         str(caminho) if caminho else ''])
        for chave, info in sorted(estado.resumos(e.cnpj).items(), key=lambda kv: kv[1].get('emissao', '')):
            if info.get('ciencia'):
                fazer = ('ciência registrada; o XML completo é baixado na próxima execução' if info.get('downloads', 0) < 3
                         else 'XML ainda indisponível — conferir a nota no portal da NF-e')
            else:
                fazer = ('manifestar a Ciência da Operação (ou rodar com --manifestar-ciencia) '
                         'para liberar o XML completo')
            emissao = info.get('emissao', '')
            pend.append([e.codigo, e.razao, chave, info.get('numero', ''), info.get('emitente', ''),
                         info.get('cnpj_emitente', ''), '/'.join(reversed(emissao.split('-'))) if emissao else '',
                         float(Decimal(info.get('valor') or '0')), info.get('ciencia') or '',
                         info.get('downloads', 0), fazer])
    for ws in (emp, docs, pend):
        for c in ws[1]:
            c.font = Font(bold=True, color='FFFFFF')
            c.fill = PatternFill('solid', fgColor='1F4E5F')
        ws.freeze_panes = 'A2'
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(50, max(10, *(len(str(c.value or '')) for c in col)))
    destino.parent.mkdir(parents=True, exist_ok=True)
    wb.save(destino)
    return destino
