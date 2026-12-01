# -*- coding: utf-8 -*-
"""Estado entre execuções e organização das pastas."""
import dataclasses
import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from robo_dfe import demo, organizacao
from robo_dfe.estado import Estado
from robo_dfe.leitura import ler_documento
from robo_dfe.util import Competencia, chave_valida, cnpj_valido, digito_chave, pasta_da_competencia

from tests import suporte as s


class TestEstado(unittest.TestCase):
    def test_nsu_janela_resumos_e_persistencia(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = Estado(Path(tmp))
            e.guardar_nsu('nfe', s.CNPJ_EMPRESA, 10)
            e.guardar_nsu('nfe', s.CNPJ_EMPRESA, 4)                            # nunca volta
            self.assertEqual((e.ultimo_nsu('nfe', s.CNPJ_EMPRESA), e.ultimo_nsu('cte', s.CNPJ_EMPRESA)), (10, 0))
            agora = dt.datetime(2026, 11, 30, 12, tzinfo=dt.timezone.utc)
            e.aguardar('nfe', s.CNPJ_EMPRESA, agora + dt.timedelta(hours=1))
            self.assertFalse(e.pode_consultar('nfe', s.CNPJ_EMPRESA, agora))
            self.assertTrue(e.pode_consultar('nfe', s.CNPJ_EMPRESA, agora + dt.timedelta(minutes=61)))
            self.assertTrue(e.pode_consultar('cte', s.CNPJ_EMPRESA, agora))
            e.registrar_resumo(s.CNPJ_EMPRESA, 'CH1', {'valor': '10.00'})
            e.marcar_ciencia(s.CNPJ_EMPRESA, 'CH1', agora)
            e.contar_download(s.CNPJ_EMPRESA, 'CH1')
            e.registrar_resumo(s.CNPJ_EMPRESA, 'CH1', {'valor': '10.00'})     # de novo: não perde a ciência
            e.registrar_canceladas(s.CNPJ_EMPRESA, {'CH9': 'cancelamento'})
            self.assertEqual((e.proximo_id_lote(), e.proximo_id_lote()), (1, 2))
            outra = Estado(Path(tmp))                                           # relido do disco
            self.assertEqual(outra.ultimo_nsu('nfe', s.CNPJ_EMPRESA), 10)
            self.assertEqual(outra.resumos(s.CNPJ_EMPRESA)['CH1']['ciencia'], '2026-11-30T12:00:00+00:00')
            self.assertEqual(outra.resumos(s.CNPJ_EMPRESA)['CH1']['downloads'], 1)
            self.assertEqual(outra.canceladas(s.CNPJ_EMPRESA), {'CH9': 'cancelamento'})
            outra.resolver_resumo(s.CNPJ_EMPRESA, 'CH1')
            outra.liberar('nfe', s.CNPJ_EMPRESA)
            self.assertEqual(outra.resumos(s.CNPJ_EMPRESA), {})
            self.assertIsNone(outra.proxima_consulta('nfe', s.CNPJ_EMPRESA))
            self.assertFalse((Path(tmp) / 'estado.tmp').exists())               # gravação atômica


class TestUtil(unittest.TestCase):
    def test_competencia_e_pasta_do_mes(self):
        self.assertEqual(Competencia.de_texto('09/2026'), Competencia(2026, 9))
        self.assertEqual(Competencia.de_texto('2026-9'), Competencia(2026, 9))
        with self.assertRaises(ValueError):
            Competencia.de_texto('setembro')
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'NFE' / '2026' / '09.2026').mkdir(parents=True)          # criada à mão pela equipe
            self.assertEqual(pasta_da_competencia(Path(tmp), Competencia(2026, 9)).name, '09.2026')
            self.assertEqual(pasta_da_competencia(Path(tmp), Competencia(2026, 10)).name, '10-2026')

    def test_chave_e_cnpj(self):
        self.assertTrue(chave_valida(s.nota().chave))
        errada = s.nota().chave[:-1] + str((int(s.nota().chave[-1]) + 1) % 10)
        self.assertFalse(chave_valida(errada))
        self.assertEqual(digito_chave('3526103' + '0' * 36), digito_chave('3526103' + '0' * 36))
        self.assertTrue(cnpj_valido(s.CNPJ_EMPRESA))
        self.assertFalse(cnpj_valido('11111111111111'))


class TestPastas(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cliente = Path(self._tmp.name) / '300 - Empresa'

    def tearDown(self):
        self._tmp.cleanup()

    def _doc(self, xml):
        return ler_documento(xml, 1, '', s.CNPJ_EMPRESA)

    def test_subpastas_por_tipo_e_papel(self):
        n = s.nota()
        casos = {
            demo.xml_proc_nfe(n): 'Entradas/NF-e/Autorizadas',
            demo.xml_res_nfe(n): 'Entradas/NF-e/Resumos sem XML completo',
            demo.xml_proc_nfe(s.nota(emit=s.CNPJ_EMPRESA, dest=s.CNPJ_OUTRO)): 'Saídas/NF-e/Autorizadas',
            demo.xml_proc_nfe(s.nota(dest=s.CNPJ_OUTRO)): 'Outras NF-e/Terceiro/Autorizadas',
            demo.xml_proc_evento_nfe(n.chave, s.CNPJ_FORNECEDOR, '110111', 'Cancelamento', n.emissao): 'Eventos/NF-e',
        }
        for xml, esperado in casos.items():
            self.assertEqual(organizacao.subpasta(self._doc(xml)).as_posix(), esperado)

    def test_nome_e_sem_sobrescrever(self):
        d = self._doc(demo.xml_proc_nfe(s.nota()))
        self.assertEqual(organizacao.nome_do_arquivo(d), f'Fornecedor Teste Ltda - NF 1234 - {d.chave}.xml')
        p1 = organizacao.salvar(d, self.cliente)
        self.assertEqual(p1.parent.as_posix().split('/NFE/')[1], '2026/10-2026/Entradas/NF-e/Autorizadas')
        p2 = organizacao.salvar(d, self.cliente)                                  # igual: não duplica
        self.assertEqual(p1, p2)
        outro = dataclasses.replace(d, xml=d.xml.replace('Produto teste', 'Produto alterado'))
        p3 = organizacao.salvar(outro, self.cliente)
        self.assertEqual(p3.name, f'Fornecedor Teste Ltda - NF 1234 - {d.chave} (2).xml')
        self.assertIn('Produto teste', p1.read_text('utf-8'))

    def test_xml_completo_substitui_o_resumo_e_cancelamento_move(self):
        n = s.nota()
        resumo = organizacao.salvar(self._doc(demo.xml_res_nfe(n)), self.cliente)
        self.assertTrue(resumo.exists())
        completo = organizacao.salvar(self._doc(demo.xml_proc_nfe(n)), self.cliente)
        self.assertFalse(resumo.exists())
        movidos = organizacao.mover_para_canceladas(self.cliente, n.chave)
        self.assertEqual(len(movidos), 1)
        self.assertFalse(completo.exists())
        self.assertEqual(Path(str(movidos[0]).replace('\\\\?\\', '')).parent.name, 'Canceladas')
        self.assertEqual(organizacao.mover_para_canceladas(Path(self._tmp.name) / 'nada', n.chave), [])

    def test_caminho_longo_so_no_windows(self):
        longo = Path('C:/' + 'x' * 250 + '/a.xml')
        with mock.patch.object(organizacao.os, 'name', 'posix'):
            self.assertEqual(organizacao.caminho_longo(longo), longo)
        with mock.patch.object(organizacao.os, 'name', 'nt'):
            self.assertEqual(organizacao.caminho_longo(Path('a.xml')), Path('a.xml'))
            if os.name == 'nt':
                self.assertTrue(str(organizacao.caminho_longo(longo)).startswith('\\\\?\\'))


if __name__ == '__main__':
    unittest.main()
