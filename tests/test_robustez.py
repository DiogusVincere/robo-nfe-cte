# -*- coding: utf-8 -*-
"""O que não pode acontecer em produção: perder documento, travar a fila, insistir depois de um 656, repetir para
sempre, esperar à toa por erro de certificado, misturar homologação com produção."""
import datetime as dt
import ssl
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from robo_dfe import demo, leitura, organizacao, sefaz
from robo_dfe.estado import Estado
from robo_dfe.modelos import HOMOLOGACAO, PRODUCAO, Documento

from tests import suporte as s
from tests.test_orquestrador import _Base


class TestTLS(unittest.TestCase):
    def test_erro_de_certificado_falha_sem_esperar(self):
        class SSLError(ConnectionError):                    # como requests.exceptions.SSLError
            pass

        class T:
            chamadas = 0

            def post(self, *_a):
                T.chamadas += 1
                raise SSLError('certificate verify failed')

        c = sefaz.ClienteDistribuicao('nfe', PRODUCAO, T())
        c.dormir = mock.Mock()
        with self.assertRaises(sefaz.ErroSefaz) as cm:
            c.consultar(s.CNPJ_EMPRESA, '35', ult_nsu=0)
        self.assertIn('TLS', str(cm.exception))
        self.assertEqual(T.chamadas, 1)
        c.dormir.assert_not_called()
        self.assertTrue(issubclass(ssl.SSLCertVerificationError, ssl.SSLError))


class TestFluxo(_Base):
    def test_depois_de_656_nao_manifesta_nem_baixa(self):
        self.rodar()
        self.relogio.avancar(minutes=61)
        self.sefaz.vazia_em[('nfe', s.CNPJ_EMPRESA)] = self.relogio()       # a SEFAZ ainda conta a hora dela
        chamadas = self.sefaz.chamadas
        res, _ = self.rodar(empresas=self.empresas[:1], manifestar_ciencia=True, servicos=('nfe',))
        self.assertTrue(any('656' in a for a in res[0].avisos))
        self.assertEqual(res[0].ciencias, 0)
        self.assertEqual(self.sefaz.chamadas, chamadas + 1)                    # só a consulta que levou o 656

    def test_ciencia_recusada_sai_da_fila_depois_de_3(self):
        self.rodar(empresas=self.empresas[:1])
        enviados = []

        def recusa(_self, cnpj, chaves, id_lote):
            enviados.append(list(chaves))
            return [sefaz.RetornoEvento(ch, '650', 'Rejeicao') for ch in chaves]

        with mock.patch.object(sefaz.ClienteManifestacao, 'ciencia', recusa):
            for _ in range(4):
                self.relogio.avancar(minutes=61)
                self.rodar(empresas=self.empresas[:1], manifestar_ciencia=True)
        self.assertEqual(len(enviados), 3)                                     # na 4ª execução, ninguém mais na fila
        info = Estado(self.pasta / 'estado').resumos(s.CNPJ_EMPRESA)
        self.assertTrue(all(v['falhas_ciencia'] == 3 and not v['ciencia'] for v in info.values()))

    def test_lote_de_ciencia_recusado_nao_impede_downloads(self):
        self.rodar(empresas=self.empresas[:1])
        est = Estado(self.pasta / 'estado')
        alguma = next(iter(est.resumos(s.CNPJ_EMPRESA)))
        est.marcar_ciencia(s.CNPJ_EMPRESA, alguma)
        self.sefaz.ciencias.add((s.CNPJ_EMPRESA, alguma))
        self.relogio.avancar(minutes=61)
        with mock.patch.object(sefaz.ClienteManifestacao, 'ciencia', side_effect=sefaz.ErroSefaz('lote recusado')):
            res, _ = self.rodar(empresas=self.empresas[:1], manifestar_ciencia=True)
        self.assertTrue(any('lote de Ciência recusado' in a for a in res[0].avisos))
        self.assertEqual(res[0].baixadas_por_chave, 1)
        self.assertEqual(res[0].erros, [])

    def test_download_que_volta_so_resumo_conta_tentativa(self):
        self.rodar(empresas=self.empresas[:1])
        est = Estado(self.pasta / 'estado')
        chave = next(iter(est.resumos(s.CNPJ_EMPRESA)))
        est.marcar_ciencia(s.CNPJ_EMPRESA, chave)
        resumo_de_novo = [x for sch, x in self.sefaz.filas[('nfe', s.CNPJ_EMPRESA)] if chave in x and 'resNFe' in x][0]
        ret = sefaz.RetornoDistribuicao('138', 'ok', 0, 0, [(0, 'resNFe_v1.01.xsd', resumo_de_novo)])
        for _ in range(3):
            self.relogio.avancar(minutes=61)
            with mock.patch.object(sefaz.ClienteDistribuicao, 'consultar', side_effect=lambda *a, **k: (
                    ret if 'chave' in k else sefaz.RetornoDistribuicao('137', 'nada', 0, 0, []))):
                res, _ = self.rodar(empresas=self.empresas[:1], servicos=('nfe',))
        info = Estado(self.pasta / 'estado').resumos(s.CNPJ_EMPRESA)[chave]
        self.assertEqual(info['downloads'], 3)
        self.assertTrue(any('após 3 tentativas' in a for a in res[0].avisos))

    def test_documento_que_nao_grava_vai_para_quarentena_e_a_fila_anda(self):
        with mock.patch('robo_dfe.orquestrador.salvar', side_effect=PermissionError('arquivo aberto no Excel')):
            res, _ = self.rodar(empresas=self.empresas[:1], servicos=('cte',))
        self.assertEqual(res[0].erros, [])
        self.assertTrue(all('não consegui gravar' in a for a in res[0].avisos))
        self.assertGreater(Estado(self.pasta / 'estado').ultimo_nsu('cte', s.CNPJ_EMPRESA), 0)
        self.assertTrue(list((self.pasta / 'estado' / 'nao_reconhecidos').rglob('*.xml')))

    def test_cancelamento_registrado_mas_nao_movido_e_refeito(self):
        n = s.nota()
        fila = self.sefaz.filas[('nfe', s.CNPJ_EMPRESA)]
        fila[:] = [('procNFe_v4.00.xsd', demo.xml_proc_nfe(n)),
                   ('procEventoNFe_v1.00.xsd', demo.xml_proc_evento_nfe(n.chave, s.CNPJ_FORNECEDOR, '110111',
                                                                         'Cancelamento', dt.date(2026, 10, 16)))]
        with mock.patch('robo_dfe.orquestrador.mover_para_canceladas', side_effect=PermissionError('travado')):
            with mock.patch.object(Estado, 'guardar_nsu', side_effect=RuntimeError('queda')):
                self.rodar(empresas=self.empresas[:1], servicos=('nfe',))       # caiu antes de avançar o NSU
        self.assertIn(n.chave, Estado(self.pasta / 'estado').canceladas(s.CNPJ_EMPRESA))
        self.rodar(empresas=self.empresas[:1], servicos=('nfe',))               # o lote vem de novo
        self.assertEqual(self.arquivos('300', 'Autorizadas'), [])
        self.assertEqual(len(self.arquivos('300', 'Entradas/NF-e/Canceladas')), 1)


class TestDados(unittest.TestCase):
    def test_competencia_pela_chave_quando_falta_a_data(self):
        n = s.nota(emissao=dt.date(2026, 9, 3))
        d = Documento('nfe', 1, n.chave)
        self.assertEqual(str(d.competencia), '09/2026')
        self.assertIsNone(Documento('nfe', 1, 'abc').competencia)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                organizacao.salvar(Documento('nfe', 1, '../../x', xml='<a/>'), Path(tmp))
            caminho = organizacao.salvar(Documento('nfe', 1, n.chave, xml='<a/>', papel='entrada'), Path(tmp))
            self.assertIn('09-2026', caminho.as_posix())
            self.assertEqual(list(Path(tmp).rglob('*.tmp')), [])                # gravação atômica

    def test_entrada_propria_e_nome_do_tomador_toma4(self):
        xml = demo.xml_proc_nfe(s.nota(emit=s.CNPJ_EMPRESA, dest=s.CNPJ_OUTRO)).replace('<tpNF>1</tpNF>', '<tpNF>0</tpNF>')
        self.assertEqual(leitura.ler_documento(xml, cnpj_empresa=s.CNPJ_EMPRESA).papel, 'entrada')
        from tests.test_leitura import _cte
        xml = _cte('0').replace('<toma3><toma>0</toma></toma3>',
                                f'<toma4><toma>4</toma><CNPJ>{s.CNPJ_OUTRO}</CNPJ><xNome>Pagador Ltda</xNome></toma4>')
        self.assertEqual(leitura.ler_documento(xml).destinatario_nome, 'Pagador Ltda')
        self.assertEqual(leitura.ler_documento(_cte('0')).destinatario_nome, 'Empresa Teste Ltda')

    def test_xml_com_entidade_externa_nao_e_resolvido(self):
        xxe = ('<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
               '<resNFe xmlns="http://www.portalfiscal.inf.br/nfe"><chNFe>&x;</chNFe></resNFe>')
        d = leitura.ler_documento(xxe)
        self.assertNotIn('root', d.chave)

    def test_estado_de_um_ambiente_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            Estado(Path(tmp)).conferir_ambiente(HOMOLOGACAO)
            Estado(Path(tmp)).conferir_ambiente(HOMOLOGACAO)
            with self.assertRaises(RuntimeError) as cm:
                Estado(Path(tmp)).conferir_ambiente(PRODUCAO)
            self.assertIn('homologação', str(cm.exception))


if __name__ == '__main__':
    unittest.main()
