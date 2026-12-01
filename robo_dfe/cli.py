# -*- coding: utf-8 -*-
"""Linha de comando.

    python -m robo_dfe --demo                                   # tudo offline, com a SEFAZ simulada
    python -m robo_dfe --demo --manifestar-ciencia              # idem, registrando a Ciência e baixando os resumos
    python -m robo_dfe --empresas empresas.json --certificados ./certificados --saida ./saida
    python -m robo_dfe ... --so nfe | --so cte                  # só um dos serviços
    python -m robo_dfe ... --homologacao                        # ambiente de homologação da SEFAZ
    python -m robo_dfe ... --manifestar-ciencia                 # registra a Ciência da Operação nos resumos"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

from .certificado import SenhaDoAmbiente, certificados_por_cnpj
from .modelos import HOMOLOGACAO, PRODUCAO, Config, carregar_empresas
from .orquestrador import abridor_mtls, executar

log = logging.getLogger('dfe')


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='robo_dfe', description='Robô de coleta de NF-e e CT-e pela distribuição da SEFAZ')
    p.add_argument('--demo', action='store_true', help='roda offline, com empresas e SEFAZ simuladas')
    p.add_argument('--empresas', type=Path, help='JSON com as empresas (o mesmo do robô de NFS-e)')
    p.add_argument('--certificados', type=Path, help='pasta com os .pfx (qualquer árvore de subpastas)')
    p.add_argument('--saida', type=Path, default=Path('saida_dfe'))
    p.add_argument('--responsavel', help='só as empresas deste responsável')
    p.add_argument('--so', choices=['nfe', 'cte'], help='só um dos serviços (padrão: os dois)')
    p.add_argument('--homologacao', action='store_true', help='usa o ambiente de homologação da SEFAZ')
    p.add_argument('--manifestar-ciencia', action='store_true',
                   help='registra a Ciência da Operação nos resumos de NF-e e baixa o XML completo (evento na SEFAZ)')
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s', datefmt='%H:%M:%S')

    if a.demo:
        from .demo import demonstracao
        for r in demonstracao(a.saida, manifestar_ciencia=a.manifestar_ciencia):
            log.info('relatório: %s', r)
        log.info('demonstração concluída — veja as pastas e os relatórios em %s', a.saida.resolve())
        return 0
    if not (a.empresas and a.certificados):
        p.error('informe --empresas e --certificados (ou use --demo)')
    empresas = [e for e in carregar_empresas(a.empresas) if not a.responsavel or e.responsavel == a.responsavel]
    senhas = SenhaDoAmbiente()
    vencidos: dict = {}
    certs = certificados_por_cnpj(a.certificados, senhas, [e.cnpj for e in empresas], vencidos)
    # Homologação tem NSU, janela e documentos PRÓPRIOS (fictícios): fica numa árvore separada, para nunca
    # adiantar o NSU de produção nem misturar notas de teste nas pastas dos clientes.
    raiz = a.saida / 'HOMOLOGACAO' if a.homologacao else a.saida
    cfg = Config(pasta_saida=raiz, pasta_estado=raiz / '_estado',
                 ambiente=HOMOLOGACAO if a.homologacao else PRODUCAO, manifestar_ciencia=a.manifestar_ciencia,
                 servicos=(a.so,) if a.so else ('nfe', 'cte'))
    for r in executar(cfg, empresas, abridor_mtls(certs, senhas), certificados=certs, vencidos=vencidos):
        log.info('relatório: %s', r)
    return 0
