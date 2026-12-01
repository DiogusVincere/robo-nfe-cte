# -*- coding: utf-8 -*-
"""Clientes SOAP 1.2 dos web services nacionais da SEFAZ (Ambiente Nacional), com mTLS pelo A1 da empresa.

  NFeDistribuicaoDFe  (nfeDistDFeInteresse)  — NF-e, resumos e eventos de interesse do CNPJ, por NSU ou por chave
  CTeDistribuicaoDFe  (cteDistDFeInteresse)  — CT-e, CT-e OS e eventos de interesse do CNPJ, por NSU
  NFeRecepcaoEvento4  (nfeRecepcaoEvento)    — só para a Ciência da Operação (210210), e só quando configurado

O transporte é separado (`Transporte`): em produção, uma sessão `requests` com mTLS; na demonstração e nos testes,
uma SEFAZ simulada que recebe exatamente os mesmos bytes. Assim o código que monta e lê o SOAP é o mesmo nos três."""
from __future__ import annotations

import dataclasses
import datetime as dt
import logging
import time
from typing import Callable, Optional, Protocol

from lxml import etree

from .leitura import decodificar_doczip
from .util import digitos, grupo, ler_xml, nome_local, texto, texto_filho

log = logging.getLogger('dfe')

SOAP12 = 'http://www.w3.org/2003/05/soap-envelope'
NS_NFE = 'http://www.portalfiscal.inf.br/nfe'
NS_CTE = 'http://www.portalfiscal.inf.br/cte'

# (serviço, ambiente) → endereço. Ambiente 1 = produção, 2 = homologação.
URLS = {
    ('nfe', '1'): 'https://www1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx',
    ('nfe', '2'): 'https://hom1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx',
    ('cte', '1'): 'https://www1.cte.fazenda.gov.br/CTeDistribuicaoDFe/CTeDistribuicaoDFe.asmx',
    ('cte', '2'): 'https://hom1.cte.fazenda.gov.br/CTeDistribuicaoDFe/CTeDistribuicaoDFe.asmx',
    ('evento', '1'): 'https://www.nfe.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx',
    ('evento', '2'): 'https://hom1.nfe.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx',
}

# Por serviço de distribuição: namespace do WSDL, operação, elemento da mensagem, namespace e versão do distDFeInt
SERVICOS = {
    'nfe': {'wsdl': 'http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe', 'operacao': 'nfeDistDFeInteresse',
            'mensagem': 'nfeDadosMsg', 'ns': NS_NFE, 'versao': '1.01', 'nome': 'NF-e'},
    'cte': {'wsdl': 'http://www.portalfiscal.inf.br/cte/wsdl/CTeDistribuicaoDFe', 'operacao': 'cteDistDFeInteresse',
            'mensagem': 'cteDadosMsg', 'ns': NS_CTE, 'versao': '1.00', 'nome': 'CT-e'},
}
WSDL_EVENTO = 'http://www.portalfiscal.inf.br/nfe/wsdl/NFeRecepcaoEvento4'

# cStat da distribuição
NENHUM_DOCUMENTO, DOCUMENTOS_LOCALIZADOS, CONSUMO_INDEVIDO = '137', '138', '656'
# cStat do evento: 135 registrado e vinculado, 136 registrado sem vínculo, 573 duplicidade (já estava registrado)
EVENTO_OK = {'135', '136', '573'}


class Transporte(Protocol):
    def post(self, url: str, corpo: bytes, headers: dict) -> tuple[int, bytes]: ...


class TransporteRequests:
    """Uma sessão `requests` já com o certificado (ver certificado.sessao_mtls)."""

    def __init__(self, sessao, timeout: float = 120):
        self.sessao, self.timeout = sessao, timeout

    def post(self, url: str, corpo: bytes, headers: dict) -> tuple[int, bytes]:
        r = self.sessao.post(url, data=corpo, headers=headers, timeout=self.timeout)
        return r.status_code, r.content


class ErroSefaz(RuntimeError):
    """Recusa definitiva (SOAP Fault, cStat de rejeição): não adianta repetir."""


@dataclasses.dataclass
class RetornoDistribuicao:
    cstat: str
    motivo: str
    ult_nsu: int
    max_nsu: int
    docs: list                                          # [(nsu, schema, xml)]
    dh_resposta: str = ''

    @property
    def fila_vazia(self) -> bool:
        """137, ou a fila alcançou o fim (ultNSU == maxNSU): a SEFAZ pede 1 hora até a próxima consulta."""
        return self.cstat == NENHUM_DOCUMENTO or (self.cstat == DOCUMENTOS_LOCALIZADOS and self.ult_nsu >= self.max_nsu)


def _envelope(corpo) -> bytes:
    env = etree.Element('{%s}Envelope' % SOAP12, nsmap={'soap12': SOAP12})
    etree.SubElement(env, '{%s}Body' % SOAP12).append(corpo)
    return etree.tostring(env, xml_declaration=True, encoding='UTF-8')


def _corpo_soap(conteudo: bytes):
    """O primeiro elemento dentro de Body; levanta ErroSefaz com o texto de um SOAP Fault."""
    raiz = ler_xml(conteudo)
    fault = grupo(raiz, 'Fault')
    if fault is not None:
        raise ErroSefaz(f"SOAP Fault: {texto(fault, 'Text') or texto(fault, 'faultstring') or 'sem descrição'}")
    corpo = grupo(raiz, 'Body')
    if corpo is None or len(corpo) == 0:
        raise ErroSefaz('resposta SOAP sem Body')
    return corpo[0]


class _ComRetentativas:
    BACKOFF = (5, 15, 45)
    REPETE = {429, 500, 502, 503, 504}
    dormir: Callable[[float], None] = staticmethod(time.sleep)

    def _post(self, transporte: Transporte, url: str, corpo: bytes, acao: str) -> bytes:
        headers = {'Content-Type': f'application/soap+xml; charset=utf-8; action="{acao}"'}
        for tentativa in range(len(self.BACKOFF) + 1):
            try:
                status, conteudo = transporte.post(url, corpo, headers)
            except Exception as e:
                # Erro de TLS (certificado recusado, cadeia do servidor desconhecida) não melhora repetindo: falha
                # já, em vez de dormir 65 s por serviço e por empresa. O resto (queda, timeout) é passageiro.
                if any(c.__name__ in ('SSLError', 'SSLCertVerificationError') for c in type(e).__mro__):
                    raise ErroSefaz(f'falha de TLS com a SEFAZ (certificado ou cadeia): {e}') from e
                status, conteudo = f'rede: {type(e).__name__}', b''
            if status == 200:
                return conteudo
            if status == 500 and b'Fault' in conteudo:                   # Fault = recusa, não instabilidade
                _corpo_soap(conteudo)
            if status not in self.REPETE and not str(status).startswith('rede'):
                raise ErroSefaz(f'HTTP {status} em {url}')
            if tentativa == len(self.BACKOFF):
                raise RuntimeError(f'SEFAZ indisponível ({status}) depois de {tentativa + 1} tentativas')
            log.warning('SEFAZ respondeu %s — nova tentativa em %ds', status, self.BACKOFF[tentativa])
            self.dormir(self.BACKOFF[tentativa])
        raise AssertionError('inalcançável')


class ClienteDistribuicao(_ComRetentativas):
    """Distribuição de DF-e de interesse de um CNPJ: NF-e (`servico='nfe'`) ou CT-e (`servico='cte'`)."""

    def __init__(self, servico: str, ambiente: str, transporte: Transporte):
        if servico not in SERVICOS:
            raise ValueError(f'serviço desconhecido: {servico}')
        self.servico, self.ambiente, self.transporte = servico, ambiente, transporte
        self.cfg = SERVICOS[servico]

    @property
    def url(self) -> str:
        return URLS[(self.servico, self.ambiente)]

    def pedido(self, cnpj: str, codigo_uf: str, ult_nsu: Optional[int] = None, nsu: Optional[int] = None,
               chave: Optional[str] = None) -> bytes:
        """distDFeInt com UMA das três formas de consulta: distNSU/ultNSU, consNSU/NSU ou consChNFe/chNFe (só NF-e)."""
        ns = self.cfg['ns']
        op = etree.Element('{%s}%s' % (self.cfg['wsdl'], self.cfg['operacao']), nsmap={None: self.cfg['wsdl']})
        msg = etree.SubElement(op, '{%s}%s' % (self.cfg['wsdl'], self.cfg['mensagem']))
        dist = etree.SubElement(msg, '{%s}distDFeInt' % ns, nsmap={None: ns})
        dist.set('versao', self.cfg['versao'])
        etree.SubElement(dist, '{%s}tpAmb' % ns).text = self.ambiente
        etree.SubElement(dist, '{%s}cUFAutor' % ns).text = codigo_uf
        etree.SubElement(dist, '{%s}CNPJ' % ns).text = digitos(cnpj)
        if chave is not None:
            if self.servico != 'nfe':
                raise ValueError('consulta por chave só existe na distribuição da NF-e')
            etree.SubElement(etree.SubElement(dist, '{%s}consChNFe' % ns), '{%s}chNFe' % ns).text = chave
        elif nsu is not None:
            etree.SubElement(etree.SubElement(dist, '{%s}consNSU' % ns), '{%s}NSU' % ns).text = f'{nsu:015d}'
        else:
            etree.SubElement(etree.SubElement(dist, '{%s}distNSU' % ns), '{%s}ultNSU' % ns).text = f'{ult_nsu or 0:015d}'
        return _envelope(op)

    @staticmethod
    def ler_retorno(conteudo: bytes) -> RetornoDistribuicao:
        corpo = _corpo_soap(conteudo)
        ret = grupo(corpo, 'retDistDFeInt')
        if ret is None:
            raise ErroSefaz('resposta sem retDistDFeInt')
        docs = []
        lote = grupo(ret, 'loteDistDFeInt')
        for dz in (lote if lote is not None else []):
            if isinstance(dz.tag, str) and nome_local(dz) == 'docZip':
                docs.append((int(dz.get('NSU') or 0), dz.get('schema') or '', decodificar_doczip(dz.text or '')))
        return RetornoDistribuicao(
            cstat=texto_filho(ret, 'cStat') or '', motivo=texto_filho(ret, 'xMotivo') or '',
            ult_nsu=int(texto_filho(ret, 'ultNSU') or 0), max_nsu=int(texto_filho(ret, 'maxNSU') or 0),
            docs=docs, dh_resposta=texto_filho(ret, 'dhResp') or '')

    def consultar(self, cnpj: str, codigo_uf: str, **forma) -> RetornoDistribuicao:
        acao = f"{self.cfg['wsdl']}/{self.cfg['operacao']}"
        return self.ler_retorno(self._post(self.transporte, self.url, self.pedido(cnpj, codigo_uf, **forma), acao))


@dataclasses.dataclass
class RetornoEvento:
    chave: str
    cstat: str
    motivo: str
    protocolo: str = ''

    @property
    def registrado(self) -> bool:
        return self.cstat in EVENTO_OK


class ClienteManifestacao(_ComRetentativas):
    """Só a CIÊNCIA DA OPERAÇÃO (210210): um evento informativo, que diz à SEFAZ que a destinatária sabe da nota e
    libera o XML completo para download. As manifestações conclusivas (Confirmação 210200, Desconhecimento 210220,
    Operação não Realizada 210240) são decisão do contador e NÃO existem neste robô."""
    TP_EVENTO = '210210'
    DESCRICAO = 'Ciencia da Operacao'
    POR_LOTE = 20                                       # máximo de eventos num envEvento

    def __init__(self, ambiente: str, transporte: Transporte, assinador: Callable):
        self.ambiente, self.transporte, self.assinador = ambiente, transporte, assinador

    def lote(self, cnpj: str, chaves: list[str], id_lote: int, agora: Optional[dt.datetime] = None) -> bytes:
        if not 1 <= len(chaves) <= self.POR_LOTE:
            raise ValueError(f'um lote de eventos tem de 1 a {self.POR_LOTE} chaves')
        # 1 minuto para trás: a SEFAZ rejeita evento "no futuro", e o relógio da máquina pode estar adiantado.
        agora = agora or (dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))) - dt.timedelta(minutes=1))
        # O envEvento é montado e ASSINADO como documento próprio, e só depois entra no SOAP: a SEFAZ confere a
        # assinatura no envEvento destacado da mensagem; com o C14N inclusivo, assinar já dentro do envelope poria
        # o namespace do SOAP no digest e a assinatura não bateria (rejeição 297).
        env = etree.Element('{%s}envEvento' % NS_NFE, nsmap={None: NS_NFE})
        env.set('versao', '1.00')
        etree.SubElement(env, '{%s}idLote' % NS_NFE).text = f'{id_lote:015d}'
        for chave in chaves:
            ev = etree.SubElement(env, '{%s}evento' % NS_NFE)
            ev.set('versao', '1.00')
            inf = etree.SubElement(ev, '{%s}infEvento' % NS_NFE)
            inf.set('Id', f'ID{self.TP_EVENTO}{chave}01')
            for tag, valor in (('cOrgao', '91'), ('tpAmb', self.ambiente), ('CNPJ', digitos(cnpj)), ('chNFe', chave),
                               ('dhEvento', agora.isoformat(timespec='seconds')), ('tpEvento', self.TP_EVENTO),
                               ('nSeqEvento', '1'), ('verEvento', '1.00')):
                etree.SubElement(inf, '{%s}%s' % (NS_NFE, tag)).text = valor
            det = etree.SubElement(inf, '{%s}detEvento' % NS_NFE)
            det.set('versao', '1.00')
            etree.SubElement(det, '{%s}descEvento' % NS_NFE).text = self.DESCRICAO
            self.assinador(inf)
        msg = etree.Element('{%s}nfeDadosMsg' % WSDL_EVENTO, nsmap={None: WSDL_EVENTO})
        msg.append(env)
        return _envelope(msg)

    @staticmethod
    def ler_retorno(conteudo: bytes) -> list[RetornoEvento]:
        corpo = _corpo_soap(conteudo)
        ret = grupo(corpo, 'retEnvEvento')
        if ret is None:
            raise ErroSefaz('resposta sem retEnvEvento')
        if (texto_filho(ret, 'cStat') or '') != '128':                 # 128 = lote de evento processado
            raise ErroSefaz(f"lote de eventos recusado: [{texto_filho(ret, 'cStat')}] {texto_filho(ret, 'xMotivo')}")
        saida = []
        for r in ret:
            if isinstance(r.tag, str) and nome_local(r) == 'retEvento':
                inf = grupo(r, 'infEvento')
                saida.append(RetornoEvento(texto(inf, 'chNFe') or '', texto(inf, 'cStat') or '',
                                           texto(inf, 'xMotivo') or '', texto(inf, 'nProt') or ''))
        return saida

    def ciencia(self, cnpj: str, chaves: list[str], id_lote: int) -> list[RetornoEvento]:
        acao = f'{WSDL_EVENTO}/nfeRecepcaoEvento'
        return self.ler_retorno(self._post(self.transporte, URLS[('evento', self.ambiente)],
                                           self.lote(cnpj, chaves, id_lote), acao))
