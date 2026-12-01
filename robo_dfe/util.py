# -*- coding: utf-8 -*-
"""Utilitários: competência, leitura tolerante de XML, nomes de arquivo, valores em Decimal e CNPJ."""
from __future__ import annotations

import dataclasses
import datetime as dt
import random
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

from lxml import etree


# Parser sem entidades externas e sem rede: o XML vem da SEFAZ, mas não custa fechar a porta (XXE).
PARSER_SEGURO = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)


def ler_xml(dados: bytes):
    return etree.fromstring(dados, parser=PARSER_SEGURO)


def digitos(v) -> str:
    return re.sub(r'\D', '', str(v or ''))


def nome_local(el) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ''


def grupo(el, *nomes: str):
    """O primeiro descendente (ou o próprio elemento) cujo nome local está em `nomes`, ignorando namespace."""
    if el is None:
        return None
    return next((e for e in el.iter() if isinstance(e.tag, str) and nome_local(e) in nomes), None)


def filho(el, nome: str):
    """O FILHO DIRETO com este nome local — para não confundir, por exemplo, emit/CNPJ com dest/CNPJ."""
    if el is None:
        return None
    return next((e for e in el if isinstance(e.tag, str) and nome_local(e) == nome), None)


def texto(el, nome: str) -> Optional[str]:
    """Texto do primeiro descendente com este nome local; None quando não existe ou está vazio."""
    achado = grupo(el, nome)
    if achado is None or not (achado.text or '').strip():
        return None
    return achado.text.strip()


def texto_filho(el, nome: str) -> Optional[str]:
    achado = filho(el, nome)
    if achado is None or not (achado.text or '').strip():
        return None
    return achado.text.strip()


def decimal(v) -> Decimal:
    """Valor monetário do XML ('1234.56') em Decimal. Vazio ou inválido vira 0 — nunca float."""
    if v in (None, ''):
        return Decimal('0')
    try:
        return Decimal(str(v).strip())
    except InvalidOperation:
        return Decimal('0')


def data_de(v: Optional[str]) -> Optional[dt.date]:
    m = re.match(r'(\d{4})-(\d{2})-(\d{2})', v or '')
    return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def nome_seguro(txt: str, limite: int = 80) -> str:
    """Nome de arquivo/pasta válido no Windows e no Linux."""
    txt = re.sub(r'[<>:"/\\|?*\x00-\x1f]', ' ', str(txt or '')).strip().rstrip('.')
    return re.sub(r'\s+', ' ', txt)[:limite].strip() or 'sem_nome'


@dataclasses.dataclass(frozen=True, order=True)
class Competencia:
    ano: int
    mes: int

    @classmethod
    def de_texto(cls, txt: str) -> 'Competencia':
        """'09/2026', '09-2026' ou '2026-09'."""
        m = re.fullmatch(r'(\d{1,2})[/-](\d{4})', txt.strip())
        if m:
            return cls(int(m.group(2)), int(m.group(1)))
        m = re.fullmatch(r'(\d{4})-(\d{1,2})', txt.strip())
        if m:
            return cls(int(m.group(1)), int(m.group(2)))
        raise ValueError(f'competência inválida: {txt!r} (use MM/AAAA)')

    @classmethod
    def de_data(cls, d: dt.date) -> 'Competencia':
        return cls(d.year, d.month)

    def __str__(self):
        return f'{self.mes:02d}/{self.ano}'

    @property
    def pasta(self) -> str:
        return f'{self.mes:02d}-{self.ano}'


RE_PASTA_MES = re.compile(r'^\s*(\d{1,2})\s*[-._ ]?\s*(\d{4})\s*$')


def pasta_da_competencia(pasta_cliente: Path, comp: Competencia) -> Path:
    """Acha-ou-cria NFE/<AAAA>/<MM-AAAA> — a mesma árvore do robô de NFS-e. Reaproveita a pasta do mês em qualquer
    grafia que a equipe tenha criado à mão ("09-2026", "09.2026", "092026", "09 2026")."""
    base = pasta_cliente / 'NFE' / str(comp.ano)
    base.mkdir(parents=True, exist_ok=True)
    for sub in sorted(base.iterdir()):
        m = RE_PASTA_MES.match(sub.name)
        if sub.is_dir() and m and (int(m.group(1)), int(m.group(2))) == (comp.mes, comp.ano):
            return sub
    alvo = base / comp.pasta
    alvo.mkdir(exist_ok=True)
    return alvo


PESOS_CNPJ = ([5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2], [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])


def cnpj_valido(cnpj: str) -> bool:
    d = [int(c) for c in digitos(cnpj)]
    if len(d) != 14 or len(set(d)) == 1:
        return False
    for tam, pesos in zip((12, 13), PESOS_CNPJ):
        resto = sum(x * p for x, p in zip(d[:tam], pesos)) % 11
        if d[tam] != (0 if resto < 2 else 11 - resto):
            return False
    return True


def cnpj_ficticio(rnd: random.Random) -> str:
    """CNPJ com dígitos verificadores válidos, gerado ao acaso — só para demonstração e testes."""
    base = [rnd.randint(0, 9) for _ in range(8)] + [0, 0, 0, 1]
    for pesos in PESOS_CNPJ:
        resto = sum(d * p for d, p in zip(base, pesos)) % 11
        base.append(0 if resto < 2 else 11 - resto)
    return ''.join(map(str, base))


def digito_chave(chave43: str) -> str:
    """Dígito verificador (módulo 11, pesos 2..9) da chave de acesso de 44 posições (NF-e, CT-e)."""
    soma, peso = 0, 2
    for c in reversed(chave43):
        soma += int(c) * peso
        peso = 2 if peso == 9 else peso + 1
    resto = soma % 11
    return '0' if resto < 2 else str(11 - resto)


def chave_valida(chave: str) -> bool:
    return bool(re.fullmatch(r'\d{44}', chave or '')) and digito_chave(chave[:43]) == chave[43]


# Códigos de UF do IBGE (os dois primeiros dígitos do código do município) — cUFAutor e cUF da chave.
UF_POR_CODIGO = {
    '11': 'RO', '12': 'AC', '13': 'AM', '14': 'RR', '15': 'PA', '16': 'AP', '17': 'TO', '21': 'MA', '22': 'PI',
    '23': 'CE', '24': 'RN', '25': 'PB', '26': 'PE', '27': 'AL', '28': 'SE', '29': 'BA', '31': 'MG', '32': 'ES',
    '33': 'RJ', '35': 'SP', '41': 'PR', '42': 'SC', '43': 'RS', '50': 'MS', '51': 'MT', '52': 'GO', '53': 'DF',
}
