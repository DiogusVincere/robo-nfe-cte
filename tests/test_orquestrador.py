# -*- coding: utf-8 -*-
"""O processo inteiro contra a SEFAZ simulada: NSU, regra de 1 hora, 656, teto, Ciência, cancelamento tardio,
falha isolada, documento desconhecido, relatório e linha de comando."""
import contextlib
import datetime as dt
import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from openpyxl import load_workbook

from robo_dfe import cli, demo
from robo_dfe.certificado import assinar_elemento
from robo_dfe.orquestrador import executar
from robo_dfe.relatorio import COLUNAS_DOCUMENTOS, COLUNAS_EMPRESAS, COLUNAS_PENDENCIAS
from robo_dfe.util import Competencia

from tests import suporte as s

COMPS = [Competencia(2026, 10), Competencia(2026, 11)]


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.pasta = Path(self._tmp.name)
        self.relogio = s.Relogio()
        self.empresas = [s.empresa('300'), s.empresa('301', cnpj=s.CNPJ_OUTRO, municipio='4106902',
                                                      responsavel='Analista 2')]
        self.sefaz = demo.SefazSimulada(self.empresas, COMPS, relogio=self.relogio)
        self.cert = s.cert_a1(self.pasta / 'certs')

    def tearDown(self):
        self._tmp.cleanup()

    def abrir(self, empresa):
        @contextlib.contextmanager
        def ctx():
            yield self.sefaz, (lambda el: assinar_elemento(el, self.cert, s.SENHA))
        return ctx()

    def rodar(self, empresas=None, **cfg):
        res = []
        rel = executar(s.config(self.pasta, **cfg), empresas or self.empresas, self.abrir, resultados=res,
                       dormir=lambda _s: None, relogio=self.relogio)
        return res, rel

    def arquivos(self, empresa_codigo, trecho):
        raiz = next(self.pasta.glob(f'saida/{empresa_codigo} - *'))
        return [p for p in raiz.rglob('*.xml') if trecho in p.as_posix()]


class TestColeta(_Base):
    def test_primeira_execucao_traz_tudo_e_organiza(self):
        res, rel = self.rodar()
        r = res[0]
        fila_nfe = self.sefaz.filas[('nfe', s.CNPJ_EMPRESA)]
        resumos = sum(1 for sch, _ in fila_nfe if sch.startswith('resNFe'))
        completas = sum(1 for sch, _ in fila_nfe if sch.startswith('procNFe'))
        self.assertEqual((r.nfe, r.resumos, r.pendentes, r.ciencias), (completas, resumos, resumos, 0))
        self.assertEqual(r.cte, sum(1 for sch, _ in self.sefaz.filas[('cte', s.CNPJ_EMPRESA)] if 'procCTe' in sch))
        self.assertEqual((r.eventos, r.canceladas, r.erros), (3, 2, []))
        self.assertEqual(len(self.arquivos('300', 'Resumos sem XML completo')), resumos)
        self.assertEqual(len(self.arquivos('300', 'Entradas/NF-e/Canceladas')), 1)
        cancelados = [p for p in self.arquivos('300', '/CT-e/') if p.parent.name == 'Cancelados']
        self.assertEqual(len(cancelados), 1)
        self.assertEqual(len(rel), 2)                                            # um por responsável

    def test_regra_de_uma_hora(self):
        self.rodar()
        chamadas = self.sefaz.chamadas
        res, _ = self.rodar()                                                    # logo em seguida: nada consultado
        self.assertEqual(self.sefaz.chamadas, chamadas)
        self.assertTrue(any('regra de 1 hora' in a for a in res[0].avisos))
        self.relogio.avancar(minutes=61)
        res, _ = self.rodar()                                                    # depois da hora: consulta, nada novo
        self.assertGreater(self.sefaz.chamadas, chamadas)
        self.assertEqual((res[0].nfe, res[0].cte, res[0].erros), (0, 0, []))

    def test_656_respeitado(self):
        self.rodar()
        (self.pasta / 'estado' / 'estado.json').write_text(
            (self.pasta / 'estado' / 'estado.json').read_text('utf-8').replace('"proxima": {', '"proxima_": {'), 'utf-8')
        res, _ = self.rodar()                                                    # estado esqueceu a janela; a SEFAZ não
        self.assertTrue(any('656' in a for a in res[0].avisos))
        self.assertEqual(res[0].erros, [])

    def test_teto_de_consultas(self):
        for _ in range(120):                                                     # fila com mais de 2 lotes
            self.sefaz.filas[('nfe', s.CNPJ_EMPRESA)].append(('procNFe_v4.00.xsd', demo.xml_proc_nfe(s.nota())))
        res, _ = self.rodar(empresas=self.empresas[:1], max_chamadas_por_servico=2)
        self.assertTrue(any('teto de 2 consultas' in a for a in res[0].avisos))

    def test_ciencia_e_download_pela_chave(self):
        res, _ = self.rodar()
        pendentes = res[0].pendentes
        self.relogio.avancar(minutes=61)
        res, rel = self.rodar(manifestar_ciencia=True)
        r = res[0]
        self.assertEqual((r.ciencias, r.baixadas_por_chave, r.pendentes), (pendentes, pendentes, 0))
        self.assertEqual(self.arquivos('300', 'Resumos sem XML completo'), [])
        self.relogio.avancar(minutes=61)
        res, _ = self.rodar(manifestar_ciencia=True)                             # o procNFe agora vem pelo NSU também
        self.assertEqual((res[0].ciencias, res[0].pendentes), (0, 0))

    def test_cancelamento_que_chega_depois_da_nota(self):
        self.rodar()
        nota = next(p for p in self.arquivos('300', 'Entradas/NF-e/Autorizadas'))
        chave = nota.stem.rsplit(' - ', 1)[1]
        self.sefaz.filas[('nfe', s.CNPJ_EMPRESA)].append(('procEventoNFe_v1.00.xsd', demo.xml_proc_evento_nfe(
            chave, s.CNPJ_FORNECEDOR, '110111', 'Cancelamento', dt.date(2026, 11, 20))))
        self.relogio.avancar(minutes=61)
        res, _ = self.rodar()
        self.assertEqual(res[0].canceladas, 1)
        self.assertFalse(nota.exists())
        self.assertTrue((nota.parent.parent / 'Canceladas' / nota.name).exists())

    def test_documento_desconhecido_e_guardado(self):
        xml = '<procMDFe xmlns="http://www.portalfiscal.inf.br/mdfe"/>'
        self.sefaz.filas[('nfe', s.CNPJ_EMPRESA)].insert(0, ('procMDFe_v3.00.xsd', xml))
        res, _ = self.rodar(empresas=self.empresas[:1])
        self.assertTrue(any('não reconhecido' in a for a in res[0].avisos))
        self.assertEqual(len(list((self.pasta / 'estado' / 'nao_reconhecidos').rglob('*.xml'))), 1)
        self.assertEqual(res[0].erros, [])

    def test_falha_isolada(self):
        quebrada = s.empresa('399', cnpj=s.CNPJ_FORNECEDOR, municipio='9999999')   # UF inválida
        res, _ = self.rodar(empresas=[quebrada] + self.empresas[:1])
        self.assertTrue(res[0].erros)
        self.assertEqual(res[1].erros, [])
        self.assertGreater(res[1].nfe, 0)

    def test_so_um_servico(self):
        res, _ = self.rodar(empresas=self.empresas[:1], servicos=('cte',))
        self.assertEqual(res[0].nfe, 0)
        self.assertGreater(res[0].cte, 0)

    def test_relatorio(self):
        _res, rel = self.rodar()
        wb = load_workbook(rel[0])
        self.assertEqual(wb.sheetnames, ['Empresas', 'Documentos', 'Pendências'])
        self.assertEqual([c.value for c in wb['Empresas'][1]], COLUNAS_EMPRESAS)
        self.assertEqual([c.value for c in wb['Documentos'][1]], COLUNAS_DOCUMENTOS)
        self.assertEqual([c.value for c in wb['Pendências'][1]], COLUNAS_PENDENCIAS)
        docs = list(wb['Documentos'].iter_rows(min_row=2, values_only=True))
        tipos = {d[1] for d in docs}
        self.assertTrue({'NF-e', 'NF-e (resumo)', 'CT-e', 'Evento NF-e', 'Evento CT-e'} <= tipos)
        self.assertTrue(all(isinstance(d[12], (int, float)) and d[12] > 0 for d in docs if d[1] in ('NF-e', 'CT-e')))
        pend = list(wb['Pendências'].iter_rows(min_row=2, values_only=True))
        self.assertTrue(pend and all('Ciência' in p[-1] for p in pend))


class TestDemoECli(unittest.TestCase):
    def test_demo_duas_vezes_e_com_ciencia(self):
        with tempfile.TemporaryDirectory() as tmp:
            r1, r2, r3 = [], [], []
            demo.demonstracao(Path(tmp), resultados=r1)
            demo.demonstracao(Path(tmp), resultados=r2)
            demo.demonstracao(Path(tmp), manifestar_ciencia=True, resultados=r3)
            self.assertTrue(all(r.nfe > 0 and r.cte > 0 and r.pendentes > 0 for r in r1))
            self.assertTrue(all(r.nfe == 0 and r.cte == 0 for r in r2))                 # NSU: nada repetido
            self.assertTrue(all(r.ciencias == r.baixadas_por_chave > 0 and r.pendentes == 0 for r in r3))
            self.assertTrue(all(not r.erros for r in r1 + r2 + r3))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(cli.main(['--demo', '--saida', tmp]), 0)
            self.assertTrue(list(Path(tmp, '_relatorios').glob('*.xlsx')))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(['--empresas', 'x.json'])


if __name__ == '__main__':
    unittest.main()
