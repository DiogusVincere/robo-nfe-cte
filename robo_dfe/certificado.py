# -*- coding: utf-8 -*-
"""Certificado A1: senha, leitura do CNPJ de dentro do .pfx, escolha por empresa, sessão mTLS e assinatura XMLDSig.

O que este módulo garante:
  • o CNPJ vem de DENTRO do certificado (CN "RAZÃO:CNPJ" ou otherName ICP-Brasil), nunca do nome do arquivo;
  • a senha vem de um SenhaProvider (variável de ambiente, cofre), nunca do código nem de log;
  • a chave privada só existe em PEM temporário enquanto a sessão mTLS está aberta, e é apagada ao sair."""
from __future__ import annotations

import abc
import base64
import contextlib
import dataclasses
import datetime as dt
import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Iterator, Optional

from lxml import etree

from .util import digitos

if TYPE_CHECKING:
    import requests


class SenhaProvider(abc.ABC):
    """De onde vem a senha do .pfx de cada CNPJ."""

    @abc.abstractmethod
    def senha(self, cnpj: str) -> str:
        ...


class SenhaDoAmbiente(SenhaProvider):
    """DFE_PFX_SENHA_<CNPJ>; se não houver, NFSE_PFX_SENHA_<CNPJ> — a mesma variável do robô de NFS-e, para o
    escritório configurar cada senha uma vez só."""
    PREFIXOS = ('DFE_PFX_SENHA_', 'NFSE_PFX_SENHA_')

    def senha(self, cnpj: str) -> str:
        for prefixo in self.PREFIXOS:
            valor = os.environ.get(prefixo + digitos(cnpj))
            if valor:
                return valor
        raise LookupError(f'senha do certificado de {digitos(cnpj)} não configurada '
                          f'(variável {self.PREFIXOS[0]}{digitos(cnpj)})')


class SenhaFixa(SenhaProvider):
    """Uma senha só, em memória — para a demonstração e para a linha de comando com um único certificado."""

    def __init__(self, senha: str):
        self._senha = senha

    def senha(self, cnpj: str) -> str:
        return self._senha


@dataclasses.dataclass
class CertificadoA1:
    caminho: Path
    cnpj: str
    titular: str
    validade: dt.datetime


OID_CNPJ_ICP_BRASIL = '2.16.76.1.3.3'


def _abrir_pfx(caminho: Path, senha: str):
    from cryptography.hazmat.primitives.serialization import pkcs12
    return pkcs12.load_key_and_certificates(caminho.read_bytes(), senha.encode() if senha else None)


def ler_certificado(caminho: Path, senha: str) -> CertificadoA1:
    from cryptography import x509
    _chave, cert, _cadeia = _abrir_pfx(caminho, senha)
    if cert is None:
        raise ValueError('pfx sem certificado')
    cn = next((a.value for a in cert.subject if a.oid == x509.NameOID.COMMON_NAME), '')
    cnpj = ''
    m = re.search(r':(\d{14})\b', cn)                    # padrão ICP-Brasil: "RAZÃO SOCIAL:12345678000195"
    if m:
        cnpj = m.group(1)
    else:
        with contextlib.suppress(x509.ExtensionNotFound):
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            for outro in san.get_values_for_type(x509.OtherName):
                if outro.type_id.dotted_string == OID_CNPJ_ICP_BRASIL:
                    achado = re.search(rb'\d{14}', outro.value)
                    cnpj = achado.group().decode() if achado else ''
    if len(cnpj) != 14:
        raise ValueError(f'não achei o CNPJ dentro de {caminho.name}')
    validade = getattr(cert, 'not_valid_after_utc', None) or cert.not_valid_after.replace(tzinfo=dt.timezone.utc)
    return CertificadoA1(caminho, cnpj, cn.split(':')[0], validade)


def certificados_por_cnpj(pasta: Path, senhas: SenhaProvider, cnpjs: Iterable[str],
                          vencidos: Optional[dict] = None) -> dict[str, CertificadoA1]:
    """De cada CNPJ pedido, o .pfx VÁLIDO que vence por último. Cada .pfx é aberto tentando cada senha DISTINTA uma
    vez, começando pela do CNPJ que aparece no caminho (o caminho só ordena as tentativas; quem decide é o CNPJ de
    dentro do certificado). Em `vencidos` ficam os CNPJs que só têm certificado vencido."""
    desejados = {digitos(c) for c in cnpjs}
    senha_de: dict[str, str] = {}
    for cnpj in sorted(desejados):
        with contextlib.suppress(LookupError):
            senha_de[cnpj] = senhas.senha(cnpj)
    agora = dt.datetime.now(dt.timezone.utc)
    achados: dict[str, CertificadoA1] = {}
    ultimos_vencidos: dict[str, CertificadoA1] = {}
    for pfx in sorted(pasta.rglob('*.pfx'), key=lambda p: p.stat().st_mtime, reverse=True):
        no_caminho = digitos(str(pfx.relative_to(pasta)))
        cert, tentadas = None, set()
        for cnpj in sorted(senha_de, key=lambda c: (c not in no_caminho, c in achados, c)):
            if senha_de[cnpj] in tentadas:
                continue
            tentadas.add(senha_de[cnpj])
            try:
                cert = ler_certificado(pfx, senha_de[cnpj])
                break
            except Exception:
                continue
        if cert is None or cert.cnpj not in desejados:
            continue
        if cert.validade <= agora:
            if cert.cnpj not in ultimos_vencidos or cert.validade > ultimos_vencidos[cert.cnpj].validade:
                ultimos_vencidos[cert.cnpj] = cert
        elif cert.cnpj not in achados or cert.validade > achados[cert.cnpj].validade:
            achados[cert.cnpj] = cert
    if vencidos is not None:
        vencidos.update({c: v for c, v in ultimos_vencidos.items() if c not in achados})
    return achados


def situacao_do_certificado(cert: Optional[CertificadoA1], vencido: Optional[CertificadoA1], aviso_dias: int,
                            agora: Optional[dt.datetime] = None) -> str:
    agora = agora or dt.datetime.now(dt.timezone.utc)
    if cert is not None:
        dias = (cert.validade - agora).days
        if dias <= aviso_dias:
            return f'vence em {cert.validade:%d/%m/%Y} ({dias} dia(s)) — renovar'
        return f'válido até {cert.validade:%d/%m/%Y}'
    if vencido is not None:
        return f'VENCIDO em {vencido.validade:%d/%m/%Y} — renovar'
    return 'não encontrado'


@contextlib.contextmanager
def sessao_mtls(cert: CertificadoA1, senha: str) -> Iterator['requests.Session']:
    """Sessão `requests` com autenticação mútua. O PEM (com a chave privada) existe só durante o `with`."""
    import requests
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
    chave, c, cadeia = _abrir_pfx(cert.caminho, senha)
    cert_pem = c.public_bytes(Encoding.PEM) + b''.join(ca.public_bytes(Encoding.PEM) for ca in (cadeia or []))
    key_pem = chave.private_bytes(Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption())
    pasta = Path(tempfile.mkdtemp(prefix='mtls_'))
    try:
        (pasta / 'cert.pem').write_bytes(cert_pem)
        (pasta / 'key.pem').write_bytes(key_pem)
        with contextlib.suppress(OSError):
            os.chmod(pasta / 'key.pem', 0o600)
        sess = requests.Session()
        sess.cert = (str(pasta / 'cert.pem'), str(pasta / 'key.pem'))
        try:
            yield sess
        finally:
            sess.close()
    finally:
        shutil.rmtree(pasta, ignore_errors=True)                       # a chave privada nunca fica no disco


# --- Assinatura XMLDSig (enveloped, RSA-SHA1, C14N inclusivo) — o padrão dos eventos da NF-e ------------------------
DS = 'http://www.w3.org/2000/09/xmldsig#'
C14N = 'http://www.w3.org/TR/2001/REC-xml-c14n-20010315'


def assinar_elemento(alvo, cert: CertificadoA1, senha: str) -> None:
    """Assina o elemento `alvo` (que tem o atributo Id), pondo <Signature> logo DEPOIS dele, no mesmo pai — como o
    leiaute da NF-e pede para infEvento (Signature é irmã de infEvento, dentro de <evento>). Reference URI="#Id";
    Signature no namespace padrão do XMLDSig, sem prefixo (a SEFAZ recusa prefixo)."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.serialization import Encoding
    chave, c, _ = _abrir_pfx(cert.caminho, senha)
    ident = alvo.get('Id')
    if not ident:
        raise ValueError('o elemento a assinar não tem Id')
    c14n = lambda el: etree.tostring(el, method='c14n', exclusive=False, with_comments=False)   # noqa: E731
    ds = lambda tag: '{%s}%s' % (DS, tag)                                                         # noqa: E731
    digest = base64.b64encode(hashlib.sha1(c14n(alvo)).digest()).decode()
    sig = etree.Element(ds('Signature'), nsmap={None: DS})
    alvo.addnext(sig)
    info = etree.SubElement(sig, ds('SignedInfo'))
    etree.SubElement(info, ds('CanonicalizationMethod')).set('Algorithm', C14N)
    etree.SubElement(info, ds('SignatureMethod')).set('Algorithm', DS + 'rsa-sha1')
    ref = etree.SubElement(info, ds('Reference'))
    ref.set('URI', '#' + ident)
    trs = etree.SubElement(ref, ds('Transforms'))
    etree.SubElement(trs, ds('Transform')).set('Algorithm', DS + 'enveloped-signature')
    etree.SubElement(trs, ds('Transform')).set('Algorithm', C14N)
    etree.SubElement(ref, ds('DigestMethod')).set('Algorithm', DS + 'sha1')
    etree.SubElement(ref, ds('DigestValue')).text = digest
    valor = chave.sign(c14n(info), padding.PKCS1v15(), hashes.SHA1())
    etree.SubElement(sig, ds('SignatureValue')).text = base64.b64encode(valor).decode()
    x509d = etree.SubElement(etree.SubElement(sig, ds('KeyInfo')), ds('X509Data'))
    etree.SubElement(x509d, ds('X509Certificate')).text = base64.b64encode(c.public_bytes(Encoding.DER)).decode()


def verificar_assinatura(alvo, certificado_der: Optional[bytes] = None) -> bool:
    """Confere a assinatura que `assinar_elemento` pôs depois de `alvo` (digest + valor). Usada pela SEFAZ simulada
    da demonstração e pelos testes."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    sig = alvo.getnext()
    if sig is None or etree.QName(sig).localname != 'Signature':
        return False
    ns = {'ds': DS}
    digest = sig.findtext('ds:SignedInfo/ds:Reference/ds:DigestValue', namespaces=ns)
    uri = sig.find('ds:SignedInfo/ds:Reference', ns).get('URI')
    if uri != '#' + (alvo.get('Id') or ''):
        return False
    c14n = lambda el: etree.tostring(el, method='c14n', exclusive=False, with_comments=False)   # noqa: E731
    if base64.b64encode(hashlib.sha1(c14n(alvo)).digest()).decode() != digest:
        return False
    der = certificado_der or base64.b64decode(sig.findtext('ds:KeyInfo/ds:X509Data/ds:X509Certificate', namespaces=ns))
    publica = x509.load_der_x509_certificate(der).public_key()
    try:
        publica.verify(base64.b64decode(sig.findtext('ds:SignatureValue', namespaces=ns)),
                       c14n(sig.find('ds:SignedInfo', ns)), padding.PKCS1v15(), hashes.SHA1())
        return True
    except Exception:
        return False
