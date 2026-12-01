# -*- coding: utf-8 -*-
"""Modelos: a empresa (cliente do escritório), a configuração e o documento fiscal já normalizado."""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path
from typing import Optional

from .util import Competencia, UF_POR_CODIGO, digitos

# Ambientes da SEFAZ (tpAmb)
PRODUCAO, HOMOLOGACAO = '1', '2'


@dataclasses.dataclass
class Empresa:
    """Um cliente do escritório. É o MESMO cadastro do robô de NFS-e (empresas.json): o código IBGE do município dá a
    UF, que vai no cUFAutor dos pedidos de distribuição."""
    codigo: str
    razao: str
    cnpj: str
    municipio_ibge: str
    responsavel: str
    pasta: Optional[Path] = None

    def __post_init__(self):
        self.cnpj = digitos(self.cnpj)

    @property
    def codigo_uf(self) -> str:
        cod = digitos(self.municipio_ibge)[:2]
        if cod not in UF_POR_CODIGO:
            raise ValueError(f'{self.razao}: município IBGE {self.municipio_ibge!r} não indica uma UF válida')
        return cod


def carregar_empresas(arquivo: Path) -> list[Empresa]:
    """JSON: [{"codigo", "razao", "cnpj", "municipio_ibge", "responsavel"}]. Campos extras são ignorados."""
    campos = {f.name for f in dataclasses.fields(Empresa)} - {'pasta'}
    return [Empresa(**{k: str(v) for k, v in e.items() if k in campos})
            for e in json.loads(arquivo.read_text('utf-8'))]


@dataclasses.dataclass
class Config:
    """Tudo o que muda de um ambiente para outro. Nenhum segredo: senhas vêm de um SenhaProvider."""
    pasta_saida: Path
    pasta_estado: Path
    ambiente: str = PRODUCAO
    pausa_entre_chamadas: float = 2.0                   # s entre dois pedidos à SEFAZ (gentileza)
    pausa_entre_empresas: float = 2.0
    espera_apos_fila_vazia: dt.timedelta = dt.timedelta(hours=1)   # regra da SEFAZ: senão, rejeição 656
    max_chamadas_por_servico: int = 60                  # teto por empresa e por serviço numa execução (60 × 50 docs)
    manifestar_ciencia: bool = False                    # registra "Ciência da Operação" nos resumos (DESLIGADO)
    max_ciencias_por_execucao: int = 50
    max_downloads_por_chave: int = 20                   # consChNFe por empresa numa execução
    aviso_certificado_dias: int = 30
    servicos: tuple = ('nfe', 'cte')


# --- O documento normalizado ------------------------------------------------------------------------------------------
# tipo:
#   'nfe'            procNFe — o XML completo da nota, com protocolo
#   'resumo_nfe'     resNFe  — só o resumo: a empresa é destinatária e ainda não manifestou (o XML completo vem depois
#                    da Ciência da Operação ou de outra manifestação)
#   'evento_nfe'     procEventoNFe — evento completo (cancelamento, carta de correção, manifestação…)
#   'resumo_evento'  resEvento — resumo de evento
#   'cte'            procCTe / procCTeOS — o CT-e completo
#   'evento_cte'     procEventoCTe
# papel (do ponto de vista da empresa):
#   NF-e: 'entrada' (destinatária), 'saida' (emitente), 'transporte' (transportadora), 'terceiro' (autXML etc.)
#   CT-e: 'tomador' (quem paga o frete), 'emitente', 'participante' (remetente, destinatário, expedidor, recebedor)

ROTULO_TIPO = {'nfe': 'NF-e', 'resumo_nfe': 'NF-e (resumo)', 'evento_nfe': 'Evento NF-e',
               'resumo_evento': 'Evento NF-e (resumo)', 'cte': 'CT-e', 'evento_cte': 'Evento CT-e'}


@dataclasses.dataclass
class Documento:
    tipo: str
    nsu: int
    chave: str
    xml: str = dataclasses.field(repr=False, default='')
    schema: str = ''
    modelo: str = ''                                    # 55, 65, 57, 67
    serie: str = ''
    numero: str = ''
    emissao: Optional[dt.date] = None
    emitente_cnpj: str = ''
    emitente_nome: str = ''
    destinatario_cnpj: str = ''                         # NF-e: dest; CT-e: o TOMADOR
    destinatario_nome: str = ''
    valor: Decimal = Decimal('0')                       # vNF (NF-e) ou vTPrest (CT-e)
    valor_icms: Decimal = Decimal('0')
    valor_ibs: Optional[Decimal] = None                 # Reforma: grupo IBSCBSTot (quando a nota já traz)
    valor_cbs: Optional[Decimal] = None
    tipo_operacao: str = ''                             # NF-e tpNF: 0 entrada, 1 saída (visão do emitente)
    situacao: str = 'autorizada'                        # autorizada, cancelada, denegada
    papel: str = ''
    cfop: str = ''                                      # CT-e: CFOP da prestação
    participantes: dict = dataclasses.field(default_factory=dict)   # CT-e: {'remetente': cnpj, ...}
    # eventos
    tipo_evento: str = ''                               # 110111, 210210…
    descricao_evento: str = ''
    sequencia_evento: str = ''
    protocolo: str = ''

    @property
    def competencia(self) -> Optional[Competencia]:
        """Mês da emissão; sem data legível, o AAMM da chave de acesso (posições 3 a 6) — documento nenhum fica
        sem pasta."""
        if self.emissao:
            return Competencia.de_data(self.emissao)
        if len(self.chave) == 44 and self.chave.isdigit() and 1 <= int(self.chave[4:6]) <= 12:
            return Competencia(2000 + int(self.chave[2:4]), int(self.chave[4:6]))
        return None

    @property
    def eh_evento(self) -> bool:
        return self.tipo in ('evento_nfe', 'resumo_evento', 'evento_cte')

    @property
    def eh_resumo(self) -> bool:
        return self.tipo in ('resumo_nfe', 'resumo_evento')

    @property
    def rotulo(self) -> str:
        return ROTULO_TIPO.get(self.tipo, self.tipo)
