# -*- coding: utf-8 -*-
"""Certificado A1: CNPJ de dentro do .pfx, escolha por empresa, senha, sessão mTLS e assinatura."""
import datetime as dt
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from cryptography import x509
from lxml import etree

from robo_dfe import certificado as c

from tests import suporte as s


def _other_name(cnpj: str) -> x509.OtherName:
    v = cnpj.encode()
    return x509.OtherName(x509.ObjectIdentifier(c.OID_CNPJ_ICP_BRASIL), b'\x13' + bytes([len(v)]) + v)


class TestCertificado(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.pasta = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_cnpj_pelo_cn_e_pelo_othername(self):
        a = c.ler_certificado(s.certificado(self.pasta, f'EMPRESA:{s.CNPJ_EMPRESA}', nome='a.pfx'), s.SENHA)
        self.assertEqual((a.cnpj, a.titular), (s.CNPJ_EMPRESA, 'EMPRESA'))
        b = c.ler_certificado(s.certificado(self.pasta, 'OUTRA LTDA', san=[_other_name(s.CNPJ_OUTRO)], nome='b.pfx'),
                              s.SENHA)
        self.assertEqual(b.cnpj, s.CNPJ_OUTRO)
        with self.assertRaises(ValueError):
            c.ler_certificado(s.certificado(self.pasta, 'SEM CNPJ', nome='x.pfx'), s.SENHA)
        with self.assertRaises(Exception):
            c.ler_certificado(self.pasta / 'a.pfx', 'errada')

    def test_escolha_por_empresa(self):
        s.certificado(self.pasta / 'qualquer', f'E:{s.CNPJ_EMPRESA}', dias=100, nome='curto.pfx')
        longo = s.certificado(self.pasta, f'E:{s.CNPJ_EMPRESA}', dias=500, nome='longo.pfx')
        venc = s.certificado(self.pasta, f'O:{s.CNPJ_OUTRO}', dias=10, inicio_ha_dias=30, nome=f'{s.CNPJ_OUTRO}.pfx')
        os.utime(venc, (time.time() + 60, time.time() + 60))
        ambiente = {f'DFE_PFX_SENHA_{s.CNPJ_EMPRESA}': s.SENHA, f'NFSE_PFX_SENHA_{s.CNPJ_OUTRO}': s.SENHA}
        vencidos = {}
        with mock.patch.dict(os.environ, ambiente), \
                mock.patch.object(c, 'ler_certificado', wraps=c.ler_certificado) as ler:
            achados = c.certificados_por_cnpj(self.pasta, c.SenhaDoAmbiente(),
                                              [s.CNPJ_EMPRESA, s.CNPJ_OUTRO, s.CNPJ_FORNECEDOR], vencidos)
        self.assertEqual(set(achados), {s.CNPJ_EMPRESA})
        self.assertEqual(achados[s.CNPJ_EMPRESA].caminho, longo)                 # o que vence por último
        self.assertEqual(set(vencidos), {s.CNPJ_OUTRO})
        self.assertEqual(ler.call_count, 3)                                      # senha igual: uma abertura por .pfx

    def test_senha_do_ambiente_com_fallback(self):
        with mock.patch.dict(os.environ, {f'NFSE_PFX_SENHA_{s.CNPJ_EMPRESA}': 'nfse'}, clear=False):
            self.assertEqual(c.SenhaDoAmbiente().senha(s.CNPJ_EMPRESA), 'nfse')
            with mock.patch.dict(os.environ, {f'DFE_PFX_SENHA_{s.CNPJ_EMPRESA}': 'dfe'}):
                self.assertEqual(c.SenhaDoAmbiente().senha(s.CNPJ_EMPRESA), 'dfe')
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(LookupError) as cm:
                c.SenhaDoAmbiente().senha(s.CNPJ_EMPRESA)
            self.assertIn(f'DFE_PFX_SENHA_{s.CNPJ_EMPRESA}', str(cm.exception))

    def test_situacao(self):
        agora = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)
        a = lambda d: c.CertificadoA1(Path('x'), s.CNPJ_EMPRESA, 'X', agora + dt.timedelta(days=d))  # noqa: E731
        self.assertEqual(c.situacao_do_certificado(a(200), None, 30, agora), 'válido até 18/06/2027')
        self.assertIn('renovar', c.situacao_do_certificado(a(5), None, 30, agora))
        self.assertEqual(c.situacao_do_certificado(None, a(-1), 30, agora), 'VENCIDO em 29/11/2026 — renovar')
        self.assertEqual(c.situacao_do_certificado(None, None, 30, agora), 'não encontrado')

    def test_sessao_mtls_apaga_a_chave(self):
        cert = s.cert_a1(self.pasta)
        with c.sessao_mtls(cert, s.SENHA) as sess:
            pem_cert, pem_chave = map(Path, sess.cert)
            self.assertIn(b'PRIVATE KEY', pem_chave.read_bytes())
        self.assertFalse(pem_chave.parent.exists())

    def test_assinatura_e_adulteracao(self):
        cert = s.cert_a1(self.pasta)
        raiz = etree.fromstring(b'<evento xmlns="http://www.portalfiscal.inf.br/nfe"><infEvento Id="ID1">'
                                b'<chNFe>1</chNFe></infEvento></evento>')
        inf = raiz[0]
        c.assinar_elemento(inf, cert, s.SENHA)
        self.assertEqual(etree.QName(inf.getnext()).localname, 'Signature')
        self.assertTrue(c.verificar_assinatura(inf))
        inf[0].text = '2'                                                        # adulterado
        self.assertFalse(c.verificar_assinatura(inf))
        with self.assertRaises(ValueError):
            c.assinar_elemento(etree.fromstring(b'<a/>'), cert, s.SENHA)


if __name__ == '__main__':
    unittest.main()
