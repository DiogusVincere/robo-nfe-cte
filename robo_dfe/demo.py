# -*- coding: utf-8 -*-
"""Demonstração offline: uma SEFAZ SIMULADA que recebe os mesmos bytes SOAP que a de verdade e responde no mesmo
leiaute — assim a demonstração exercita o código real de montagem do pedido, leitura do retorno, docZip (gzip +
base64), NSU, regra de 1 hora, assinatura da Ciência da Operação (conferida pela simulada) e download pela chave.

Tudo é fictício: empresas, fornecedores, transportadoras, chaves (com dígito verificador válido) e certificados
(autoassinados, gerados na hora numa pasta temporária e apagados no fim)."""
from __future__ import annotations

import base64
import contextlib
import dataclasses
import datetime as dt
import gzip
import random
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Callable, Optional

from lxml import etree

from .certificado import CertificadoA1, assinar_elemento, verificar_assinatura
from .modelos import Config, Empresa
from .sefaz import NS_CTE, NS_NFE, SOAP12
from .util import Competencia, cnpj_ficticio, digito_chave, digitos, grupo, nome_local, texto, texto_filho

FUSO = dt.timezone(dt.timedelta(hours=-3))
PRODUTOS = [('Papel A4 75g (caixa)', '48025610', Decimal('289.90')), ('Toner para impressora', '84439933', Decimal('412.00')),
            ('Cadeira de escritório', '94013000', Decimal('899.00')), ('Notebook 14"', '84713012', Decimal('4390.00')),
            ('Detergente industrial 5L', '34022000', Decimal('62.50')), ('Parafuso sextavado (cento)', '73181500', Decimal('37.80')),
            ('Cabo de rede Cat6 (caixa 305m)', '85444900', Decimal('980.00')), ('Óleo lubrificante 20L', '27101932', Decimal('655.00'))]
FORNECEDORES = ['Distribuidora Alfa Ltda', 'Comercial Beta Eireli', 'Indústria Gama S.A.', 'Atacado Delta Ltda',
                'Suprimentos Épsilon Ltda', 'Fábrica Zeta Ltda']
TRANSPORTADORAS = ['Transportes Ômega Ltda', 'Rodoviário Sigma Ltda', 'Logística Kappa Ltda']


def chave_de_acesso(cuf: str, emissao: dt.date, cnpj: str, modelo: str, serie: int, numero: int, codigo: int) -> str:
    base = f'{cuf}{emissao:%y%m}{cnpj}{modelo}{serie:03d}{numero:09d}1{codigo:08d}'
    return base + digito_chave(base)


def _sub(pai, tag, valor=None, ns=NS_NFE, **attrs):
    el = etree.SubElement(pai, '{%s}%s' % (ns, tag), **attrs)
    if valor is not None:
        el.text = str(valor)
    return el


def _xml(raiz) -> str:
    return etree.tostring(raiz, encoding='UTF-8', xml_declaration=True).decode('utf-8')


def _dh(d: dt.date, hora: int = 10) -> str:
    return dt.datetime(d.year, d.month, d.day, hora, 0, 0, tzinfo=FUSO).isoformat()


@dataclasses.dataclass
class NotaFicticia:
    chave: str
    numero: int
    emissao: dt.date
    emit_cnpj: str
    emit_nome: str
    dest_cnpj: str
    dest_nome: str
    valor: Decimal
    icms: Decimal
    produto: str
    ncm: str
    cfop: str
    uf_emit: str
    ibs: Optional[Decimal] = None
    cbs: Optional[Decimal] = None


def xml_proc_nfe(n: NotaFicticia) -> str:
    raiz = etree.Element('{%s}nfeProc' % NS_NFE, nsmap={None: NS_NFE}, versao='4.00')
    nfe = _sub(raiz, 'NFe')
    inf = _sub(nfe, 'infNFe', Id='NFe' + n.chave, versao='4.00')
    ide = _sub(inf, 'ide')
    for tag, v in (('cUF', n.chave[:2]), ('cNF', n.chave[35:43]), ('natOp', 'Venda de mercadoria'), ('mod', '55'),
                   ('serie', '1'), ('nNF', n.numero), ('dhEmi', _dh(n.emissao)), ('tpNF', '1'),
                   ('idDest', '1' if n.cfop.startswith('5') else '2'), ('tpImp', '1'), ('tpEmis', '1'),
                   ('cDV', n.chave[-1]), ('tpAmb', '1'), ('finNFe', '1'), ('indFinal', '0'), ('indPres', '9')):
        _sub(ide, tag, v)
    emit = _sub(inf, 'emit')
    _sub(emit, 'CNPJ', n.emit_cnpj)
    _sub(emit, 'xNome', n.emit_nome)
    _sub(_sub(emit, 'enderEmit'), 'UF', n.uf_emit)
    _sub(emit, 'CRT', '3')
    dest = _sub(inf, 'dest')
    _sub(dest, 'CNPJ', n.dest_cnpj)
    _sub(dest, 'xNome', n.dest_nome)
    _sub(dest, 'indIEDest', '1')
    det = _sub(inf, 'det', nItem='1')
    prod = _sub(det, 'prod')
    for tag, v in (('cProd', '001'), ('xProd', n.produto), ('NCM', n.ncm), ('CFOP', n.cfop), ('uCom', 'UN'),
                   ('qCom', '1.0000'), ('vUnCom', f'{n.valor:.2f}'), ('vProd', f'{n.valor:.2f}')):
        _sub(prod, tag, v)
    total = _sub(inf, 'total')
    tot = _sub(total, 'ICMSTot')
    for tag, v in (('vBC', n.valor), ('vICMS', n.icms), ('vProd', n.valor), ('vNF', n.valor)):
        _sub(tot, tag, f'{v:.2f}')
    if n.ibs is not None:                                 # grupo da Reforma (NT 2025.002), quando a nota já traz
        g = _sub(total, 'IBSCBSTot')
        _sub(g, 'vBCIBSCBS', f'{n.valor:.2f}')
        _sub(_sub(g, 'gIBS'), 'vIBS', f'{n.ibs:.2f}')
        _sub(_sub(g, 'gCBS'), 'vCBS', f'{n.cbs:.2f}')
    _sub(_sub(inf, 'transp'), 'modFrete', '0')
    prot = _sub(_sub(raiz, 'protNFe', versao='4.00'), 'infProt')
    for tag, v in (('tpAmb', '1'), ('chNFe', n.chave), ('dhRecbto', _dh(n.emissao, 11)),
                   ('nProt', f'135{n.chave[2:6]}{n.numero:08d}'), ('cStat', '100'), ('xMotivo', 'Autorizado o uso da NF-e')):
        _sub(prot, tag, v)
    return _xml(raiz)


def xml_res_nfe(n: NotaFicticia) -> str:
    raiz = etree.Element('{%s}resNFe' % NS_NFE, nsmap={None: NS_NFE}, versao='1.01')
    for tag, v in (('chNFe', n.chave), ('CNPJ', n.emit_cnpj), ('xNome', n.emit_nome), ('IE', '123456789'),
                   ('dhEmi', _dh(n.emissao)), ('tpNF', '1'), ('vNF', f'{n.valor:.2f}'), ('digVal', 'ZGVtbw=='),
                   ('dhRecbto', _dh(n.emissao, 11)), ('nProt', f'135{n.numero:012d}'), ('cSitNFe', '1')):
        _sub(raiz, tag, v)
    return _xml(raiz)


def xml_proc_evento_nfe(chave: str, cnpj_autor: str, tp: str, desc: str, quando: dt.date, seq: int = 1) -> str:
    raiz = etree.Element('{%s}procEventoNFe' % NS_NFE, nsmap={None: NS_NFE}, versao='1.00')
    inf = _sub(_sub(raiz, 'evento', versao='1.00'), 'infEvento', Id=f'ID{tp}{chave}{seq:02d}')
    for tag, v in (('cOrgao', chave[:2]), ('tpAmb', '1'), ('CNPJ', cnpj_autor), ('chNFe', chave),
                   ('dhEvento', _dh(quando, 15)), ('tpEvento', tp), ('nSeqEvento', seq), ('verEvento', '1.00')):
        _sub(inf, tag, v)
    _sub(_sub(inf, 'detEvento', versao='1.00'), 'descEvento', desc)
    ret = _sub(_sub(raiz, 'retEvento', versao='1.00'), 'infEvento')
    for tag, v in (('cStat', '135'), ('xMotivo', 'Evento registrado e vinculado a NF-e'), ('chNFe', chave),
                   ('tpEvento', tp), ('nProt', f'135{chave[25:34]}{seq:03d}')):
        _sub(ret, tag, v)
    return _xml(raiz)


def xml_proc_cte(chave: str, numero: int, emissao: dt.date, emit: tuple, rem: tuple, dest: tuple, toma: str,
                 valor: Decimal, cfop: str) -> str:
    raiz = etree.Element('{%s}cteProc' % NS_CTE, nsmap={None: NS_CTE}, versao='4.00')
    inf = _sub(_sub(raiz, 'CTe', ns=NS_CTE), 'infCte', ns=NS_CTE, Id='CTe' + chave, versao='4.00')
    ide = _sub(inf, 'ide', ns=NS_CTE)
    for tag, v in (('cUF', chave[:2]), ('CFOP', cfop), ('natOp', 'Prestação de serviço de transporte'),
                   ('mod', '57'), ('serie', '1'), ('nCT', numero), ('dhEmi', _dh(emissao)), ('tpCTe', '0'),
                   ('modal', '01'), ('tpServ', '0')):
        _sub(ide, tag, v, ns=NS_CTE)
    _sub(_sub(ide, 'toma3', ns=NS_CTE), 'toma', toma, ns=NS_CTE)
    for grupo_, (cnpj, nome) in (('emit', emit), ('rem', rem), ('dest', dest)):
        g = _sub(inf, grupo_, ns=NS_CTE)
        _sub(g, 'CNPJ', cnpj, ns=NS_CTE)
        _sub(g, 'xNome', nome, ns=NS_CTE)
    vp = _sub(inf, 'vPrest', ns=NS_CTE)
    _sub(vp, 'vTPrest', f'{valor:.2f}', ns=NS_CTE)
    _sub(vp, 'vRec', f'{valor:.2f}', ns=NS_CTE)
    icms = _sub(_sub(_sub(inf, 'imp', ns=NS_CTE), 'ICMS', ns=NS_CTE), 'ICMS00', ns=NS_CTE)
    _sub(icms, 'vICMS', f'{(valor * Decimal("0.12")).quantize(Decimal("0.01"))}', ns=NS_CTE)
    prot = _sub(_sub(raiz, 'protCTe', ns=NS_CTE, versao='4.00'), 'infProt', ns=NS_CTE)
    for tag, v in (('chCTe', chave), ('nProt', f'135{numero:012d}'), ('cStat', '100'),
                   ('xMotivo', 'Autorizado o uso do CT-e')):
        _sub(prot, tag, v, ns=NS_CTE)
    return _xml(raiz)


def xml_proc_evento_cte(chave: str, cnpj_autor: str, tp: str, desc: str, quando: dt.date) -> str:
    raiz = etree.Element('{%s}procEventoCTe' % NS_CTE, nsmap={None: NS_CTE}, versao='4.00')
    inf = _sub(_sub(raiz, 'eventoCTe', ns=NS_CTE, versao='4.00'), 'infEvento', ns=NS_CTE, Id=f'ID{tp}{chave}001')
    for tag, v in (('cOrgao', chave[:2]), ('tpAmb', '1'), ('CNPJ', cnpj_autor), ('chCTe', chave),
                   ('dhEvento', _dh(quando, 16)), ('tpEvento', tp), ('nSeqEvento', '1')):
        _sub(inf, tag, v, ns=NS_CTE)
    _sub(_sub(inf, 'detEvento', ns=NS_CTE, versaoEvento='4.00'), 'descEvento', desc, ns=NS_CTE)
    return _xml(raiz)


class SefazSimulada:
    """Responde como o Ambiente Nacional, para um conjunto de empresas fictícias geradas com semente fixa.

    Comportamento reproduzido: lotes de até 50 docZip por consulta; cStat 138/137; ultNSU/maxNSU; 656 se o mesmo
    CNPJ consultar de novo antes de `janela` depois de uma fila vazia; resNFe para parte das entradas, cujo XML
    completo só sai (pela chave e, depois, pelo NSU) depois da Ciência da Operação; a assinatura do evento é
    CONFERIDA (digest e valor) — evento mal assinado é rejeitado com 297."""

    def __init__(self, empresas: list[Empresa], competencias: list[Competencia], semente: int = 2026,
                 janela: dt.timedelta = dt.timedelta(hours=1), relogio: Callable[[], dt.datetime] = None):
        self.janela = janela
        self.relogio = relogio or (lambda: dt.datetime.now(dt.timezone.utc))
        self.filas: dict[tuple, list] = {}                # (serviço, cnpj) → [(schema, xml)]
        self.completas: dict[str, str] = {}               # chave → procNFe (das que chegaram só como resumo)
        self.ciencias: set[tuple] = set()                 # (cnpj, chave)
        self.vazia_em: dict[tuple, dt.datetime] = {}
        self.chamadas = 0
        for emp in empresas:
            self._gerar(emp, competencias, random.Random(f'{semente}-{emp.cnpj}'))

    # --- geração dos documentos ------------------------------------------------------------------------------------
    def _gerar(self, emp: Empresa, comps: list[Competencia], rnd: random.Random):
        nfe, cte = self.filas.setdefault(('nfe', emp.cnpj), []), self.filas.setdefault(('cte', emp.cnpj), [])
        uf_emp = emp.codigo_uf
        fornecedores = [(cnpj_ficticio(rnd), nome, rnd.choice(['35', '35', '41', '31'])) for nome in FORNECEDORES]
        transportadoras = [(cnpj_ficticio(rnd), nome) for nome in TRANSPORTADORAS]
        notas = []
        for comp in comps:
            for _ in range(rnd.randint(4, 8)):
                f_cnpj, f_nome, f_uf = rnd.choice(fornecedores)
                prod, ncm, preco = rnd.choice(PRODUTOS)
                valor = (preco * rnd.randint(1, 12)).quantize(Decimal('0.01'))
                emissao = dt.date(comp.ano, comp.mes, rnd.randint(1, 28))
                numero = rnd.randint(1000, 99999)
                ibs = cbs = None
                if emissao >= dt.date(2026, 8, 3):        # campos IBS/CBS (alíquotas de teste de 2026)
                    ibs, cbs = (valor * Decimal('0.001')).quantize(Decimal('0.01')), (valor * Decimal('0.009')).quantize(Decimal('0.01'))
                n = NotaFicticia(chave_de_acesso(f_uf, emissao, f_cnpj, '55', 1, numero, rnd.randint(0, 99999999)),
                                 numero, emissao, f_cnpj, f_nome, emp.cnpj, emp.razao, valor,
                                 (valor * Decimal('0.18' if f_uf == uf_emp else '0.12')).quantize(Decimal('0.01')),
                                 prod, ncm, '5102' if f_uf == uf_emp else '6102', f_uf, ibs, cbs)
                notas.append(n)
        notas.sort(key=lambda n: n.emissao)
        for i, n in enumerate(notas):
            if i % 3 == 2:                                # 1 em 3: só o resumo, até a Ciência da Operação
                nfe.append(('resNFe_v1.01.xsd', xml_res_nfe(n)))
                self.completas[n.chave] = xml_proc_nfe(n)
            else:
                nfe.append(('procNFe_v4.00.xsd', xml_proc_nfe(n)))
        if len(notas) > 3:                                # uma carta de correção (não cancela) e um cancelamento
            cce = notas[1]
            nfe.append(('procEventoNFe_v1.00.xsd', xml_proc_evento_nfe(
                cce.chave, cce.emit_cnpj, '110110', 'Carta de Correcao', cce.emissao + dt.timedelta(days=1))))
            canc = notas[3]
            nfe.append(('procEventoNFe_v1.00.xsd', xml_proc_evento_nfe(
                canc.chave, canc.emit_cnpj, '110111', 'Cancelamento', canc.emissao + dt.timedelta(days=1))))
        for comp in comps:
            for k in range(rnd.randint(2, 4)):
                t_cnpj, t_nome = rnd.choice(transportadoras)
                f_cnpj, f_nome, _ = rnd.choice(fornecedores)
                emissao = dt.date(comp.ano, comp.mes, rnd.randint(1, 28))
                numero = rnd.randint(100, 9999)
                chave = chave_de_acesso(uf_emp, emissao, t_cnpj, '57', 1, numero, rnd.randint(0, 99999999))
                if k % 2 == 0:                            # a empresa despacha e paga o frete: tomador = remetente
                    rem, dest, toma, cfop = (emp.cnpj, emp.razao), (f_cnpj, f_nome), '0', '5353'
                else:                                     # a empresa recebe; quem paga é o remetente (fornecedor)
                    rem, dest, toma, cfop = (f_cnpj, f_nome), (emp.cnpj, emp.razao), '0', '6353'
                valor = Decimal(rnd.randint(8000, 95000)) / 100
                cte.append(('procCTe_v4.00.xsd', xml_proc_cte(chave, numero, emissao, (t_cnpj, t_nome), rem, dest,
                                                               toma, valor, cfop)))
        if cte:
            ultimo = etree.fromstring(cte[-1][1].encode())
            ch = texto(ultimo, 'chCTe')
            cte.append(('procEventoCTe_v4.00.xsd', xml_proc_evento_cte(
                ch, texto(grupo(ultimo, 'emit'), 'CNPJ'), '110111', 'Cancelamento', dt.date.today())))

    # --- o "web service" -------------------------------------------------------------------------------------------
    def post(self, url: str, corpo: bytes, headers: dict) -> tuple[int, bytes]:
        self.chamadas += 1
        if 'application/soap+xml' not in headers.get('Content-Type', ''):
            return 415, b''
        raiz = etree.fromstring(corpo)
        if 'RecepcaoEvento' in url:
            return 200, self._evento(raiz)
        servico = 'cte' if 'CTeDistribuicao' in url else 'nfe'
        return 200, self._distribuicao(servico, raiz)

    def _resposta(self, servico: str, cstat: str, motivo: str, ult: int, maximo: int, docs: list) -> bytes:
        ns = NS_NFE if servico == 'nfe' else NS_CTE
        wsdl = f'http://www.portalfiscal.inf.br/{servico}/wsdl/{"NFe" if servico == "nfe" else "CTe"}DistribuicaoDFe'
        op = f'{servico}DistDFeInteresse'
        env = etree.Element('{%s}Envelope' % SOAP12, nsmap={'soap': SOAP12})
        res = etree.SubElement(etree.SubElement(etree.SubElement(env, '{%s}Body' % SOAP12),
                                                '{%s}%sResponse' % (wsdl, op), nsmap={None: wsdl}),
                               '{%s}%sResult' % (wsdl, op))
        ret = etree.SubElement(res, '{%s}retDistDFeInt' % ns, nsmap={None: ns}, versao='1.01')
        for tag, v in (('tpAmb', '1'), ('verAplic', 'SIMULADA'), ('cStat', cstat), ('xMotivo', motivo),
                       ('dhResp', self.relogio().astimezone(FUSO).isoformat(timespec='seconds')),
                       ('ultNSU', f'{ult:015d}'), ('maxNSU', f'{maximo:015d}')):
            etree.SubElement(ret, '{%s}%s' % (ns, tag)).text = v
        if docs:
            lote = etree.SubElement(ret, '{%s}loteDistDFeInt' % ns)
            for nsu, schema, xml in docs:
                dz = etree.SubElement(lote, '{%s}docZip' % ns, NSU=f'{nsu:015d}', schema=schema)
                dz.text = base64.b64encode(gzip.compress(xml.encode('utf-8'))).decode()
        return etree.tostring(env, xml_declaration=True, encoding='UTF-8')

    def _distribuicao(self, servico: str, raiz) -> bytes:
        dist = grupo(raiz, 'distDFeInt')
        cnpj = digitos(texto_filho(dist, 'CNPJ'))
        fila = self.filas.get((servico, cnpj), [])
        agora = self.relogio()
        chave = texto(dist, 'chNFe')
        if chave:                                           # consChNFe
            if (cnpj, chave) in self.ciencias and chave in self.completas:
                return self._resposta(servico, '138', 'Documento localizado', 0, len(fila),
                                      [(0, 'procNFe_v4.00.xsd', self.completas[chave])])
            return self._resposta(servico, '137', 'Nenhum documento localizado', 0, len(fila), [])
        vazia = self.vazia_em.get((servico, cnpj))
        if vazia and agora - vazia < self.janela:
            return self._resposta(servico, '656', 'Rejeicao: Consumo Indevido', 0, len(fila), [])
        ult = int(texto(dist, 'ultNSU') or 0)
        lote = [(i + 1, s, x) for i, (s, x) in enumerate(fila) if i + 1 > ult][:50]
        if not lote:
            self.vazia_em[(servico, cnpj)] = agora
            return self._resposta(servico, '137', 'Nenhum documento localizado', ult, len(fila), [])
        if lote[-1][0] >= len(fila):
            self.vazia_em[(servico, cnpj)] = agora
        return self._resposta(servico, '138', 'Documento localizado', lote[-1][0], len(fila), lote)

    def _evento(self, raiz) -> bytes:
        # Como a SEFAZ: o envEvento é destacado da mensagem SOAP (sem as declarações de namespace que ele só herdava
        # do envelope) antes de conferir a assinatura.
        env_evento = etree.fromstring(etree.tostring(grupo(raiz, 'envEvento')))
        etree.cleanup_namespaces(env_evento)
        resultado = etree.Element('{%s}retEnvEvento' % NS_NFE, nsmap={None: NS_NFE}, versao='1.00')
        for tag, v in (('idLote', texto_filho(env_evento, 'idLote')), ('tpAmb', '1'), ('verAplic', 'SIMULADA'),
                       ('cOrgao', '91'), ('cStat', '128'), ('xMotivo', 'Lote de Evento Processado')):
            etree.SubElement(resultado, '{%s}%s' % (NS_NFE, tag)).text = v
        for ev in env_evento:
            if not (isinstance(ev.tag, str) and nome_local(ev) == 'evento'):
                continue
            inf = grupo(ev, 'infEvento')
            cnpj, chave = texto_filho(inf, 'CNPJ'), texto_filho(inf, 'chNFe')
            if not verificar_assinatura(inf):
                cstat, motivo = '297', 'Rejeicao: Assinatura difere do calculado'
            elif chave not in self.completas:
                cstat, motivo = '136', 'Evento registrado, mas nao vinculado a NF-e'
            elif (cnpj, chave) in self.ciencias:
                cstat, motivo = '573', 'Rejeicao: Duplicidade de evento'
            else:
                self.ciencias.add((cnpj, chave))
                cstat, motivo = '135', 'Evento registrado e vinculado a NF-e'
                self.filas.setdefault(('nfe', cnpj), []).append(('procNFe_v4.00.xsd', self.completas[chave]))
            r = etree.SubElement(etree.SubElement(resultado, '{%s}retEvento' % NS_NFE, versao='1.00'),
                                 '{%s}infEvento' % NS_NFE)
            for tag, v in (('tpAmb', '1'), ('cStat', cstat), ('xMotivo', motivo), ('chNFe', chave),
                           ('tpEvento', '210210'), ('nProt', f'891{chave[25:37]}' if cstat == '135' else '')):
                etree.SubElement(r, '{%s}%s' % (NS_NFE, tag)).text = v or None
        env = etree.Element('{%s}Envelope' % SOAP12, nsmap={'soap': SOAP12})
        wsdl = 'http://www.portalfiscal.inf.br/nfe/wsdl/NFeRecepcaoEvento4'
        etree.SubElement(etree.SubElement(env, '{%s}Body' % SOAP12), '{%s}nfeResultMsg' % wsdl,
                         nsmap={None: wsdl}).append(resultado)
        return etree.tostring(env, xml_declaration=True, encoding='UTF-8')


# --- certificados fictícios para assinar a Ciência na demonstração --------------------------------------------------
def certificado_ficticio(pasta: Path, empresa: Empresa, senha: str) -> CertificadoA1:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nome = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, f'{empresa.razao.upper()}:{empresa.cnpj}')])
    agora = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(agora - dt.timedelta(days=1))
            .not_valid_after(agora + dt.timedelta(days=365)).sign(chave, hashes.SHA256()))
    caminho = pasta / f'{empresa.cnpj}.pfx'
    caminho.write_bytes(pkcs12.serialize_key_and_certificates(
        b'demo', chave, cert, None, serialization.BestAvailableEncryption(senha.encode())))
    return CertificadoA1(caminho, empresa.cnpj, empresa.razao.upper(), cert.not_valid_after_utc)


def empresas_ficticias() -> list[Empresa]:
    rnd = random.Random(42)
    municipios = ['3509502', '3509502', '3550308', '4106902']
    return [Empresa(str(200 + i), f'Comércio Exemplo {chr(65 + i)} Ltda', cnpj_ficticio(rnd), municipios[i],
                    ['Analista 1', 'Analista 2'][i % 2]) for i in range(4)]


def demonstracao(saida: Path, manifestar_ciencia: bool = False, resultados: Optional[list] = None) -> list[Path]:
    """Coleta completa, offline. Rode de novo na mesma pasta: o NSU guardado faz a segunda execução não trazer nada
    repetido; com `manifestar_ciencia`, os resumos viram NF-e completas."""
    from .orquestrador import executar
    hoje = dt.date.today()
    anterior = (hoje.replace(day=1) - dt.timedelta(days=1))
    comps = [Competencia(anterior.year, anterior.month), Competencia(hoje.year, hoje.month)]
    empresas = empresas_ficticias()
    # Na demonstração a "1 hora" da SEFAZ vira zero, para dar para rodar duas vezes seguidas.
    cfg = Config(pasta_saida=saida, pasta_estado=saida / '_estado', pausa_entre_chamadas=0, pausa_entre_empresas=0,
                 espera_apos_fila_vazia=dt.timedelta(0), manifestar_ciencia=manifestar_ciencia)
    sefaz = SefazSimulada(empresas, comps, janela=dt.timedelta(0))
    senha = 'demo'
    with tempfile.TemporaryDirectory(prefix='certs_demo_') as tmp:
        certs = {e.cnpj: certificado_ficticio(Path(tmp), e, senha) for e in empresas}

        @contextlib.contextmanager
        def abrir(empresa: Empresa):
            cert = certs[empresa.cnpj]
            yield sefaz, (lambda el: assinar_elemento(el, cert, senha))

        return executar(cfg, empresas, abrir, certificados=certs, resultados=resultados, dormir=lambda s: None)
