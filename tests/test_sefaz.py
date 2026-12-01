# -*- coding: utf-8 -*-
"""Clientes SOAP: o pedido que vai, a leitura do que volta, novas tentativas e o lote da Ciência da Operação."""
import base64
import datetime as dt
import gzip
import tempfile
import unittest
from pathlib import Path

from lxml import etree

from robo_dfe import demo, sefaz
from robo_dfe.certificado import assinar_elemento, verificar_assinatura

from tests import suporte as s

NS = {'s': sefaz.SOAP12, 'n': sefaz.NS_NFE, 'c': sefaz.NS_CTE}


class _Transporte:
    def __init__(self, roteiro):
        self.roteiro, self.pedidos = list(roteiro), []

    def post(self, url, corpo, headers):
        self.pedidos.append((url, corpo, headers))
        item = self.roteiro.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _retorno(cstat='138', ult=2, maximo=5, docs=()):
    lote = ''.join(f'<docZip NSU="{n:015d}" schema="{sch}">{base64.b64encode(gzip.compress(x.encode())).decode()}'
                   f'</docZip>' for n, sch, x in docs)
    return (f'<soap:Envelope xmlns:soap="{sefaz.SOAP12}"><soap:Body><nfeDistDFeInteresseResponse '
            f'xmlns="http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe"><nfeDistDFeInteresseResult>'
            f'<retDistDFeInt xmlns="{sefaz.NS_NFE}" versao="1.01"><tpAmb>1</tpAmb><cStat>{cstat}</cStat>'
            f'<xMotivo>ok</xMotivo><dhResp>2026-11-30T10:00:00-03:00</dhResp><ultNSU>{ult:015d}</ultNSU>'
            f'<maxNSU>{maximo:015d}</maxNSU>{"<loteDistDFeInt>" + lote + "</loteDistDFeInt>" if docs else ""}'
            f'</retDistDFeInt></nfeDistDFeInteresseResult></nfeDistDFeInteresseResponse></soap:Body>'
            f'</soap:Envelope>').encode()


FAULT = (f'<soap:Envelope xmlns:soap="{sefaz.SOAP12}"><soap:Body><soap:Fault><soap:Code><soap:Value>soap:Sender'
         f'</soap:Value></soap:Code><soap:Reason><soap:Text>Certificado invalido</soap:Text></soap:Reason>'
         f'</soap:Fault></soap:Body></soap:Envelope>').encode()


class TestPedido(unittest.TestCase):
    def test_distribuicao_nfe_por_ultimo_nsu(self):
        c = sefaz.ClienteDistribuicao('nfe', '1', None)
        raiz = etree.fromstring(c.pedido('12.345.678/0001-95', '35', ult_nsu=42))
        dist = raiz.find('s:Body/{%s}nfeDistDFeInteresse/{%s}nfeDadosMsg/n:distDFeInt'
                         % ((sefaz.SERVICOS['nfe']['wsdl'],) * 2), NS)
        self.assertEqual(dist.get('versao'), '1.01')
        self.assertEqual([etree.QName(e).localname for e in dist], ['tpAmb', 'cUFAutor', 'CNPJ', 'distNSU'])
        self.assertEqual(dist.findtext('n:CNPJ', namespaces=NS), '12345678000195')
        self.assertEqual(dist.findtext('n:cUFAutor', namespaces=NS), '35')
        self.assertEqual(dist.findtext('n:distNSU/n:ultNSU', namespaces=NS), '000000000000042')
        self.assertEqual(c.url, sefaz.URLS[('nfe', '1')])

    def test_consulta_por_nsu_e_por_chave(self):
        c = sefaz.ClienteDistribuicao('nfe', '2', None)
        raiz = etree.fromstring(c.pedido(s.CNPJ_EMPRESA, '35', nsu=7))
        self.assertEqual(raiz.findtext('.//n:consNSU/n:NSU', namespaces=NS), '000000000000007')
        self.assertEqual(raiz.findtext('.//n:tpAmb', namespaces=NS), '2')
        raiz = etree.fromstring(c.pedido(s.CNPJ_EMPRESA, '35', chave='1' * 44))
        self.assertEqual(raiz.findtext('.//n:consChNFe/n:chNFe', namespaces=NS), '1' * 44)
        self.assertIn('hom1', c.url)

    def test_distribuicao_cte(self):
        c = sefaz.ClienteDistribuicao('cte', '1', None)
        raiz = etree.fromstring(c.pedido(s.CNPJ_EMPRESA, '41', ult_nsu=0))
        dist = raiz.find('.//c:distDFeInt', NS)
        self.assertEqual(dist.get('versao'), '1.00')
        self.assertEqual(dist.findtext('c:distNSU/c:ultNSU', namespaces=NS), '0' * 15)
        self.assertIsNotNone(raiz.find('.//{%s}cteDadosMsg' % sefaz.SERVICOS['cte']['wsdl']))
        with self.assertRaises(ValueError):
            c.pedido(s.CNPJ_EMPRESA, '41', chave='1' * 44)
        with self.assertRaises(ValueError):
            sefaz.ClienteDistribuicao('mdfe', '1', None)


class TestRetorno(unittest.TestCase):
    def test_le_lote_com_docs_compactados(self):
        n = s.nota()
        r = sefaz.ClienteDistribuicao.ler_retorno(_retorno('138', 2, 5, [(1, 'resNFe_v1.01.xsd', demo.xml_res_nfe(n)),
                                                                         (2, 'procNFe_v4.00.xsd', demo.xml_proc_nfe(n))]))
        self.assertEqual((r.cstat, r.ult_nsu, r.max_nsu, len(r.docs)), ('138', 2, 5, 2))
        self.assertEqual(r.docs[0][:2], (1, 'resNFe_v1.01.xsd'))
        self.assertIn('<resNFe', r.docs[0][2])
        self.assertFalse(r.fila_vazia)

    def test_fila_vazia(self):
        self.assertTrue(sefaz.ClienteDistribuicao.ler_retorno(_retorno('137', 5, 5)).fila_vazia)
        self.assertTrue(sefaz.ClienteDistribuicao.ler_retorno(_retorno('138', 5, 5, [(5, 'x', '<a/>')])).fila_vazia)
        self.assertFalse(sefaz.ClienteDistribuicao.ler_retorno(_retorno('656', 0, 0)).fila_vazia)

    def test_fault_e_resposta_sem_retorno(self):
        with self.assertRaises(sefaz.ErroSefaz) as cm:
            sefaz.ClienteDistribuicao.ler_retorno(FAULT)
        self.assertIn('Certificado invalido', str(cm.exception))
        with self.assertRaises(sefaz.ErroSefaz):
            sefaz.ClienteDistribuicao.ler_retorno(f'<e:Envelope xmlns:e="{sefaz.SOAP12}"><e:Body><x/></e:Body>'
                                                  f'</e:Envelope>'.encode())


class TestRetentativas(unittest.TestCase):
    def _cliente(self, roteiro):
        t = _Transporte(roteiro)
        c = sefaz.ClienteDistribuicao('nfe', '1', t)
        c.esperas = []
        c.dormir = c.esperas.append
        return c, t

    def test_passageiro_e_repetido(self):
        c, t = self._cliente([ConnectionError('caiu'), (503, b''), (200, _retorno('137', 0, 0))])
        self.assertEqual(c.consultar(s.CNPJ_EMPRESA, '35', ult_nsu=0).cstat, '137')
        self.assertEqual(c.esperas, [5, 15])
        url, _corpo, headers = t.pedidos[0]
        self.assertTrue(headers['Content-Type'].startswith('application/soap+xml; charset=utf-8; action='))
        self.assertTrue(headers['Content-Type'].endswith('/NFeDistribuicaoDFe/nfeDistDFeInteresse"'))

    def test_fault_e_erro_definitivo_nao_repetem(self):
        c, t = self._cliente([(500, FAULT), (200, b'')])
        with self.assertRaises(sefaz.ErroSefaz):
            c.consultar(s.CNPJ_EMPRESA, '35', ult_nsu=0)
        self.assertEqual((len(t.pedidos), c.esperas), (1, []))
        c, t = self._cliente([(403, b''), (200, b'')])
        with self.assertRaises(sefaz.ErroSefaz):
            c.consultar(s.CNPJ_EMPRESA, '35', ult_nsu=0)
        self.assertEqual(len(t.pedidos), 1)

    def test_desiste(self):
        c, t = self._cliente([(503, b'')] * 4)
        with self.assertRaises(RuntimeError) as cm:
            c.consultar(s.CNPJ_EMPRESA, '35', ult_nsu=0)
        self.assertIn('depois de 4 tentativas', str(cm.exception))


class TestCiencia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.cert = s.cert_a1(Path(cls._tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_lote_assinado_confere_destacado_do_soap(self):
        manif = sefaz.ClienteManifestacao('1', None, lambda el: assinar_elemento(el, self.cert, s.SENHA))
        chaves = [s.nota(numero=i).chave for i in (1, 2)]
        corpo = manif.lote(s.CNPJ_EMPRESA, chaves, 9, dt.datetime(2026, 11, 30, 10, 0, tzinfo=dt.timezone.utc))
        raiz = etree.fromstring(corpo)
        env = raiz.find('.//n:envEvento', NS)
        self.assertEqual(env.findtext('n:idLote', namespaces=NS), '000000000000009')
        infs = env.findall('n:evento/n:infEvento', NS)
        self.assertEqual([i.get('Id') for i in infs], [f'ID210210{c}01' for c in chaves])
        self.assertEqual(infs[0].findtext('n:cOrgao', namespaces=NS), '91')
        self.assertEqual(infs[0].findtext('n:detEvento/n:descEvento', namespaces=NS), 'Ciencia da Operacao')
        self.assertEqual(infs[0].findtext('n:dhEvento', namespaces=NS), '2026-11-30T10:00:00+00:00')
        # como a SEFAZ confere: envEvento destacado da mensagem, sem as declarações herdadas do envelope
        destacado = etree.fromstring(etree.tostring(env))
        etree.cleanup_namespaces(destacado)
        for inf in destacado.findall('n:evento/n:infEvento', NS):
            self.assertTrue(verificar_assinatura(inf))
            self.assertIsNone(inf.getnext().prefix)                    # Signature sem prefixo

    def test_limites_do_lote(self):
        manif = sefaz.ClienteManifestacao('1', None, lambda el: None)
        with self.assertRaises(ValueError):
            manif.lote(s.CNPJ_EMPRESA, [], 1)
        with self.assertRaises(ValueError):
            manif.lote(s.CNPJ_EMPRESA, ['1' * 44] * 21, 1)

    def test_retorno_dos_eventos(self):
        wsdl = sefaz.WSDL_EVENTO
        ret = (f'<soap:Envelope xmlns:soap="{sefaz.SOAP12}"><soap:Body><nfeResultMsg xmlns="{wsdl}">'
               f'<retEnvEvento xmlns="{sefaz.NS_NFE}" versao="1.00"><idLote>1</idLote><cStat>128</cStat>'
               f'<xMotivo>Lote processado</xMotivo>'
               f'<retEvento versao="1.00"><infEvento><cStat>135</cStat><xMotivo>ok</xMotivo><chNFe>{"1" * 44}</chNFe>'
               f'<nProt>891</nProt></infEvento></retEvento>'
               f'<retEvento versao="1.00"><infEvento><cStat>573</cStat><xMotivo>dup</xMotivo><chNFe>{"2" * 44}</chNFe>'
               f'</infEvento></retEvento>'
               f'<retEvento versao="1.00"><infEvento><cStat>650</cStat><xMotivo>nao</xMotivo><chNFe>{"3" * 44}</chNFe>'
               f'</infEvento></retEvento></retEnvEvento></nfeResultMsg></soap:Body></soap:Envelope>').encode()
        r = sefaz.ClienteManifestacao.ler_retorno(ret)
        self.assertEqual([(x.cstat, x.registrado) for x in r], [('135', True), ('573', True), ('650', False)])
        with self.assertRaises(sefaz.ErroSefaz):
            sefaz.ClienteManifestacao.ler_retorno(ret.replace(b'<cStat>128</cStat>', b'<cStat>215</cStat>'))


if __name__ == '__main__':
    unittest.main()
