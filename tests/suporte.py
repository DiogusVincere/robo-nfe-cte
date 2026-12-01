# -*- coding: utf-8 -*-
"""Apoio aos testes: empresas, notas e certificados FICTÍCIOS, relógio controlável e SEFAZ simulada."""
import datetime as dt
import logging
import random
from decimal import Decimal
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12

from robo_dfe import demo
from robo_dfe.certificado import CertificadoA1
from robo_dfe.modelos import Config, Empresa
from robo_dfe.util import Competencia, cnpj_ficticio

logging.getLogger('dfe').addHandler(logging.NullHandler())
logging.getLogger('dfe').propagate = False

_rnd = random.Random(7)
CNPJ_EMPRESA = cnpj_ficticio(_rnd)
CNPJ_FORNECEDOR = cnpj_ficticio(_rnd)
CNPJ_TRANSPORTADORA = cnpj_ficticio(_rnd)
CNPJ_OUTRO = cnpj_ficticio(_rnd)
COMP = Competencia(2026, 10)
SENHA = 'senha-de-teste'


def empresa(codigo='300', cnpj=CNPJ_EMPRESA, municipio='3509502', responsavel='Analista 1') -> Empresa:
    return Empresa(codigo, f'Empresa Teste {codigo} Ltda', cnpj, municipio, responsavel)


def nota(numero=1234, emissao=dt.date(2026, 10, 15), emit=CNPJ_FORNECEDOR, dest=CNPJ_EMPRESA,
         valor=Decimal('1000.00'), ibs=None, cbs=None, uf='35') -> demo.NotaFicticia:
    chave = demo.chave_de_acesso(uf, emissao, emit, '55', 1, numero, 12345678)
    return demo.NotaFicticia(chave, numero, emissao, emit, 'Fornecedor Teste Ltda', dest, 'Empresa Teste Ltda',
                             valor, (valor * Decimal('0.18')).quantize(Decimal('0.01')), 'Produto teste', '48025610',
                             '5102', 'SP', ibs, cbs)


def config(pasta: Path, **kw) -> Config:
    base = dict(pasta_saida=pasta / 'saida', pasta_estado=pasta / 'estado', pausa_entre_chamadas=0,
                pausa_entre_empresas=0)
    base.update(kw)
    return Config(**base)


class Relogio:
    """Relógio que só anda quando o teste manda."""

    def __init__(self, inicio=dt.datetime(2026, 11, 30, 12, 0, tzinfo=dt.timezone.utc)):
        self.agora = inicio

    def __call__(self):
        return self.agora

    def avancar(self, **kw):
        self.agora += dt.timedelta(**kw)


def certificado(pasta: Path, cn: str, dias=365, inicio_ha_dias=1, san=None, nome='cert.pfx', senha=SENHA):
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    n = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, cn)])
    agora = dt.datetime.now(dt.timezone.utc)
    b = (x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(chave.public_key())
         .serial_number(x509.random_serial_number())
         .not_valid_before(agora - dt.timedelta(days=inicio_ha_dias))
         .not_valid_after(agora - dt.timedelta(days=inicio_ha_dias) + dt.timedelta(days=dias)))
    if san:
        b = b.add_extension(x509.SubjectAlternativeName(san), critical=False)
    cert = b.sign(chave, hashes.SHA256())
    caminho = pasta / nome
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_bytes(pkcs12.serialize_key_and_certificates(
        b'teste', chave, cert, None, serialization.BestAvailableEncryption(senha.encode())))
    return caminho


def cert_a1(pasta: Path, cnpj=CNPJ_EMPRESA) -> CertificadoA1:
    caminho = certificado(pasta, f'EMPRESA TESTE:{cnpj}', nome=f'{cnpj}.pfx')
    return CertificadoA1(caminho, cnpj, 'EMPRESA TESTE', dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=364))
