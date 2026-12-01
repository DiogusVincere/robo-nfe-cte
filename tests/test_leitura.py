# -*- coding: utf-8 -*-
"""Leitura dos documentos distribuídos: tipos, papéis, valores em Decimal, situação e cancelamentos."""
import base64
import datetime as dt
import gzip
import unittest
from decimal import Decimal

from robo_dfe import demo, leitura
from robo_dfe.util import chave_valida

from tests import suporte as s


class TestNFe(unittest.TestCase):
    def test_proc_nfe_de_entrada(self):
        n = s.nota(ibs=Decimal('1.00'), cbs=Decimal('9.00'))
        d = leitura.ler_documento(demo.xml_proc_nfe(n), 7, 'procNFe_v4.00.xsd', s.CNPJ_EMPRESA)
        self.assertEqual((d.tipo, d.papel, d.modelo, d.numero, d.serie), ('nfe', 'entrada', '55', '1234', '1'))
        self.assertEqual(d.chave, n.chave)
        self.assertTrue(chave_valida(d.chave))
        self.assertEqual(d.emissao, dt.date(2026, 10, 15))
        self.assertEqual((d.emitente_cnpj, d.destinatario_cnpj), (s.CNPJ_FORNECEDOR, s.CNPJ_EMPRESA))
        self.assertEqual(d.valor, Decimal('1000.00'))
        self.assertIsInstance(d.valor, Decimal)
        self.assertEqual(d.valor_icms, Decimal('180.00'))
        self.assertEqual((d.valor_ibs, d.valor_cbs), (Decimal('1.00'), Decimal('9.00')))
        self.assertEqual((d.situacao, d.nsu, d.protocolo[:3]), ('autorizada', 7, '135'))
        self.assertEqual(str(d.competencia), '10/2026')

    def test_sem_grupo_ibs_cbs_fica_none(self):
        d = leitura.ler_documento(demo.xml_proc_nfe(s.nota()), cnpj_empresa=s.CNPJ_EMPRESA)
        self.assertIsNone(d.valor_ibs)
        self.assertIsNone(d.valor_cbs)

    def test_papel_saida_transporte_e_terceiro(self):
        saida = leitura.ler_documento(demo.xml_proc_nfe(s.nota(emit=s.CNPJ_EMPRESA, dest=s.CNPJ_OUTRO)),
                                      cnpj_empresa=s.CNPJ_EMPRESA)
        self.assertEqual(saida.papel, 'saida')
        terceiro = leitura.ler_documento(demo.xml_proc_nfe(s.nota(dest=s.CNPJ_OUTRO)), cnpj_empresa=s.CNPJ_EMPRESA)
        self.assertEqual(terceiro.papel, 'terceiro')
        terceiro.participantes['transportador'] = s.CNPJ_EMPRESA
        self.assertEqual(leitura.papel_de(terceiro, s.CNPJ_EMPRESA), 'transporte')

    def test_situacao_pelo_cstat_do_protocolo(self):
        xml = demo.xml_proc_nfe(s.nota()).replace('<cStat>100</cStat>', '<cStat>302</cStat>')
        self.assertEqual(leitura.ler_documento(xml).situacao, 'denegada')
        xml = demo.xml_proc_nfe(s.nota()).replace('<cStat>100</cStat>', '<cStat>999</cStat>')
        self.assertEqual(leitura.ler_documento(xml).situacao, 'cStat 999')

    def test_resumo_traz_numero_e_serie_da_chave(self):
        n = s.nota(numero=987654)
        d = leitura.ler_documento(demo.xml_res_nfe(n), 3, 'resNFe_v1.01.xsd', s.CNPJ_EMPRESA)
        self.assertEqual((d.tipo, d.papel, d.numero, d.serie, d.modelo), ('resumo_nfe', 'entrada', '987654', '1', '55'))
        self.assertEqual((d.emitente_cnpj, d.valor, d.situacao), (s.CNPJ_FORNECEDOR, Decimal('1000.00'), 'autorizada'))
        self.assertTrue(d.eh_resumo)
        cancelado = demo.xml_res_nfe(n).replace('<cSitNFe>1</cSitNFe>', '<cSitNFe>3</cSitNFe>')
        self.assertEqual(leitura.ler_documento(cancelado).situacao, 'cancelada')

    def test_partes_da_chave(self):
        n = s.nota(numero=42)
        self.assertEqual(leitura.partes_da_chave(n.chave),
                         {'uf': '35', 'cnpj': s.CNPJ_FORNECEDOR, 'modelo': '55', 'serie': '1', 'numero': '42'})
        self.assertEqual(leitura.partes_da_chave('123'), {})


class TestEventos(unittest.TestCase):
    def test_evento_de_cancelamento_e_carta_de_correcao(self):
        n = s.nota()
        canc = leitura.ler_documento(demo.xml_proc_evento_nfe(n.chave, s.CNPJ_FORNECEDOR, '110111', 'Cancelamento',
                                                              dt.date(2026, 10, 20)), cnpj_empresa=s.CNPJ_EMPRESA)
        self.assertEqual((canc.tipo, canc.papel, canc.tipo_evento, canc.chave), ('evento_nfe', 'evento', '110111', n.chave))
        self.assertEqual((canc.descricao_evento, canc.emissao), ('Cancelamento', dt.date(2026, 10, 20)))
        self.assertTrue(canc.eh_evento)
        cce = leitura.ler_documento(demo.xml_proc_evento_nfe(n.chave, s.CNPJ_FORNECEDOR, '110110', 'Carta de Correcao',
                                                             dt.date(2026, 10, 18)))
        subst = leitura.ler_documento(demo.xml_proc_evento_nfe(s.nota(numero=9).chave, s.CNPJ_FORNECEDOR, '110112',
                                                               'Cancelamento por substituicao', dt.date(2026, 10, 19)))
        self.assertEqual(leitura.cancelamentos([canc, cce, subst]),
                         {n.chave: 'cancelamento', subst.chave: 'cancelamento por substituição'})

    def test_resumo_de_evento(self):
        xml = (f'<resEvento xmlns="http://www.portalfiscal.inf.br/nfe" versao="1.01"><cOrgao>35</cOrgao>'
               f'<CNPJ>{s.CNPJ_FORNECEDOR}</CNPJ><chNFe>{s.nota().chave}</chNFe><dhEvento>2026-10-20T10:00:00-03:00'
               f'</dhEvento><tpEvento>110111</tpEvento><nSeqEvento>1</nSeqEvento><xEvento>Cancelamento</xEvento>'
               f'<dhRecbto>2026-10-20T10:00:01-03:00</dhRecbto><nProt>135260000000001</nProt></resEvento>')
        d = leitura.ler_documento(xml)
        self.assertEqual((d.tipo, d.tipo_evento, d.descricao_evento, d.protocolo),
                         ('resumo_evento', '110111', 'Cancelamento', '135260000000001'))
        self.assertEqual(leitura.cancelamentos([d]), {s.nota().chave: 'cancelamento'})

    def test_evento_cte(self):
        xml = demo.xml_proc_evento_cte('3' * 44, s.CNPJ_TRANSPORTADORA, '110111', 'Cancelamento', dt.date(2026, 10, 5))
        d = leitura.ler_documento(xml)
        self.assertEqual((d.tipo, d.chave, d.tipo_evento), ('evento_cte', '3' * 44, '110111'))
        self.assertEqual(leitura.cancelamentos([d]), {'3' * 44: 'cancelamento'})


def _cte(toma='0', rem=None, dest=None):
    rem = rem or (s.CNPJ_EMPRESA, 'Empresa Teste Ltda')
    dest = dest or (s.CNPJ_FORNECEDOR, 'Fornecedor Teste Ltda')
    chave = demo.chave_de_acesso('35', dt.date(2026, 10, 3), s.CNPJ_TRANSPORTADORA, '57', 1, 555, 1)
    return demo.xml_proc_cte(chave, 555, dt.date(2026, 10, 3), (s.CNPJ_TRANSPORTADORA, 'Transportadora Teste'),
                             rem, dest, toma, Decimal('350.00'), '5353')


class TestCTe(unittest.TestCase):
    def test_empresa_remetente_e_tomadora(self):
        d = leitura.ler_documento(_cte('0'), cnpj_empresa=s.CNPJ_EMPRESA)
        self.assertEqual((d.tipo, d.papel, d.modelo, d.numero, d.cfop), ('cte', 'tomador', '57', '555', '5353'))
        self.assertEqual((d.destinatario_cnpj, d.destinatario_nome), (s.CNPJ_EMPRESA, 'Empresa Teste Ltda'))
        self.assertEqual((d.valor, d.valor_icms), (Decimal('350.00'), Decimal('42.00')))
        self.assertEqual(d.participantes, {'remetente': s.CNPJ_EMPRESA, 'destinatario': s.CNPJ_FORNECEDOR})

    def test_empresa_destinataria_sem_pagar_o_frete(self):
        d = leitura.ler_documento(_cte('0', rem=(s.CNPJ_FORNECEDOR, 'F'), dest=(s.CNPJ_EMPRESA, 'E')),
                                  cnpj_empresa=s.CNPJ_EMPRESA)
        self.assertEqual((d.papel, d.destinatario_cnpj), ('participante', s.CNPJ_FORNECEDOR))
        d = leitura.ler_documento(_cte('3', rem=(s.CNPJ_FORNECEDOR, 'F'), dest=(s.CNPJ_EMPRESA, 'E')),
                                  cnpj_empresa=s.CNPJ_EMPRESA)
        self.assertEqual(d.papel, 'tomador')                       # toma=3: o destinatário paga

    def test_tomador_outro_toma4_e_emitente(self):
        xml = _cte('0').replace('<toma3><toma>0</toma></toma3>',
                                f'<toma4><toma>4</toma><CNPJ>{s.CNPJ_OUTRO}</CNPJ><xNome>Outro</xNome></toma4>')
        d = leitura.ler_documento(xml, cnpj_empresa=s.CNPJ_OUTRO)
        self.assertEqual((d.papel, d.destinatario_cnpj), ('tomador', s.CNPJ_OUTRO))
        self.assertEqual(leitura.ler_documento(_cte(), cnpj_empresa=s.CNPJ_TRANSPORTADORA).papel, 'emitente')
        self.assertEqual(leitura.ler_documento(_cte(), cnpj_empresa=s.CNPJ_OUTRO).papel, 'terceiro')


class TestDiversos(unittest.TestCase):
    def test_doczip_com_e_sem_gzip(self):
        xml = '<resNFe>ação</resNFe>'
        self.assertEqual(leitura.decodificar_doczip(base64.b64encode(gzip.compress(xml.encode())).decode()), xml)
        self.assertEqual(leitura.decodificar_doczip(base64.b64encode(xml.encode()).decode()), xml)

    def test_tipo_desconhecido(self):
        with self.assertRaises(ValueError):
            leitura.ler_documento('<procMDFe/>', 1, 'procMDFe_v3.00.xsd')


if __name__ == '__main__':
    unittest.main()
