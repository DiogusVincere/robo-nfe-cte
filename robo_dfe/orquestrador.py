# -*- coding: utf-8 -*-
"""O processo de uma execução, empresa por empresa:

  1. NF-e: distribuição por NSU até a fila esvaziar (ou até o teto da execução); cada documento é lido, ganha o papel
     da empresa (entrada, saída, transporte…) e é gravado na pasta do mês dele.
  2. NF-e: se `manifestar_ciencia` estiver LIGADO, registra a Ciência da Operação nos resumos (resNFe) que ainda não
     têm o XML completo e, em seguida, baixa cada um pela chave (consChNFe). Desligado, os resumos ficam listados
     como pendência no relatório.
  3. CT-e: distribuição por NSU, do mesmo jeito.
  4. Cancelamentos: o evento move a nota já gravada de Autorizadas/ para Canceladas/, e fica guardado para a nota
     que chegar depois dele.

Regras da SEFAZ respeitadas: fila vazia (cStat 137, ou ultNSU = maxNSU) → só consulta de novo depois de 1 hora; o
mesmo depois de um 656 (consumo indevido). O estado guarda essa janela por serviço e CNPJ, e a execução seguinte
pula quem ainda está dentro dela, com o horário no relatório.
Falha isolada: erro numa empresa (ou num serviço) vira pendência e o robô segue."""
from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import logging
import os
import time
from pathlib import Path
from typing import Callable, ContextManager, Optional

from .certificado import CertificadoA1, SenhaProvider, assinar_elemento, sessao_mtls, situacao_do_certificado
from .estado import Estado
from .leitura import cancelamentos, ler_documento
from .modelos import Config, Documento, Empresa
from .organizacao import mover_para_canceladas, salvar
from .sefaz import (CONSUMO_INDEVIDO, DOCUMENTOS_LOCALIZADOS, NENHUM_DOCUMENTO, ClienteDistribuicao,
                    ClienteManifestacao, ErroSefaz, TransporteRequests)
from .util import nome_seguro

log = logging.getLogger('dfe')

NOME_SERVICO = {'nfe': 'NF-e', 'cte': 'CT-e'}
# Abre o canal com a SEFAZ para uma empresa: devolve (transporte, assinador). Em produção, mTLS com o A1 da empresa.
Abridor = Callable[[Empresa], ContextManager[tuple]]


@dataclasses.dataclass
class ResultadoEmpresa:
    empresa: Empresa
    certificado: str = ''
    nfe: int = 0                                        # NF-e completas novas
    resumos: int = 0                                    # resumos novos (sem XML completo)
    cte: int = 0
    eventos: int = 0
    canceladas: int = 0
    ciencias: int = 0                                   # Ciência da Operação registradas agora
    baixadas_por_chave: int = 0
    pendentes: int = 0                                  # resumos ainda sem XML completo (todas as execuções)
    documentos: list = dataclasses.field(default_factory=list)   # [(Documento, Path|None)]
    avisos: list = dataclasses.field(default_factory=list)
    erros: list = dataclasses.field(default_factory=list)
    bloqueado: set = dataclasses.field(default_factory=set)        # serviços que levaram 656 nesta execução


def _agora() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Coletor:
    def __init__(self, cfg: Config, estado: Estado, dormir: Callable[[float], None] = time.sleep,
                 relogio: Callable[[], dt.datetime] = _agora):
        self.cfg, self.estado, self.dormir, self.relogio = cfg, estado, dormir, relogio

    # --- 1 e 3: distribuição por NSU -------------------------------------------------------------------------------
    def distribuir(self, empresa: Empresa, servico: str, cliente: ClienteDistribuicao, res: ResultadoEmpresa) -> None:
        nome, cnpj = NOME_SERVICO[servico], empresa.cnpj
        if not self.estado.pode_consultar(servico, cnpj, self.relogio()):
            prox = self.estado.proxima_consulta(servico, cnpj)
            res.avisos.append(f'{nome}: a SEFAZ só aceita nova consulta depois de '
                              f'{prox.astimezone():%d/%m %H:%M} (regra de 1 hora) — nada consultado agora')
            return
        ult = self.estado.ultimo_nsu(servico, cnpj)
        for chamada in range(self.cfg.max_chamadas_por_servico):
            if chamada:
                self.dormir(self.cfg.pausa_entre_chamadas)
            ret = cliente.consultar(cnpj, empresa.codigo_uf, ult_nsu=ult)
            if ret.cstat == CONSUMO_INDEVIDO:
                self.estado.aguardar(servico, cnpj, self.relogio() + self.cfg.espera_apos_fila_vazia)
                res.avisos.append(f'{nome}: SEFAZ recusou por consumo indevido (656) — nova tentativa em 1 hora')
                res.bloqueado.add(servico)
                return
            if ret.cstat not in (NENHUM_DOCUMENTO, DOCUMENTOS_LOCALIZADOS):
                raise ErroSefaz(f'{nome}: [{ret.cstat}] {ret.motivo}')
            self._processar(empresa, ret.docs, res)
            self.estado.guardar_nsu(servico, cnpj, ret.ult_nsu)      # só depois de tudo gravado
            log.info('   %s: NSU %d de %d, %d documento(s) neste lote', nome, ret.ult_nsu, ret.max_nsu, len(ret.docs))
            ult = max(ult, ret.ult_nsu)
            if ret.fila_vazia:
                self.estado.aguardar(servico, cnpj, self.relogio() + self.cfg.espera_apos_fila_vazia)
                return
        res.avisos.append(f'{nome}: parei no teto de {self.cfg.max_chamadas_por_servico} consultas com documentos '
                          f'ainda na fila — a próxima execução continua do NSU {ult}')

    def _quarentena(self, cnpj: str, nsu: int, xml: str, motivo: str, res: ResultadoEmpresa) -> None:
        """Documento que não deu para ler ou gravar: guardado à parte, com aviso, para não travar a fila do NSU."""
        destino = self.cfg.pasta_estado / 'nao_reconhecidos' / cnpj / f'{nsu:015d}.xml'
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(xml, 'utf-8')
        res.avisos.append(f'NSU {nsu}: {motivo} — guardado em {destino}')

    def _processar(self, empresa: Empresa, brutos: list, res: ResultadoEmpresa) -> None:
        cnpj = empresa.cnpj
        docs: list[Documento] = []
        for nsu, schema, xml in brutos:
            try:
                docs.append(ler_documento(xml, nsu, schema, cnpj))
            except Exception as e:                                       # schema novo/desconhecido: guarda e avisa
                self._quarentena(cnpj, nsu, xml, f'documento não reconhecido ({schema or e})', res)
        ja_vistas = dict(self.estado.canceladas(cnpj))                  # cópia: o estado muda logo abaixo
        deste_lote = cancelamentos(docs)
        self.estado.registrar_canceladas(cnpj, deste_lote)
        canceladas = self.estado.canceladas(cnpj)
        for doc in docs:
            if not doc.eh_evento and doc.chave in canceladas:
                doc.situacao = 'cancelada'
            try:
                caminho = salvar(doc, empresa.pasta)
            except Exception as e:                                       # arquivo travado, nome inválido…
                self._quarentena(cnpj, doc.nsu, doc.xml, f'não consegui gravar {doc.rotulo} {doc.chave} ({e})', res)
                continue
            if doc.tipo == 'resumo_nfe' and doc.papel == 'entrada':
                if doc.situacao == 'autorizada':
                    self.estado.registrar_resumo(cnpj, doc.chave, {
                        'emitente': doc.emitente_nome, 'cnpj_emitente': doc.emitente_cnpj, 'numero': doc.numero,
                        'valor': str(doc.valor), 'emissao': doc.emissao.isoformat() if doc.emissao else ''})
                res.resumos += 1
            elif doc.tipo == 'nfe':
                self.estado.resolver_resumo(cnpj, doc.chave)
                res.nfe += 1
            elif doc.tipo == 'cte':
                res.cte += 1
            else:
                res.eventos += 1
            res.documentos.append((doc, caminho))
        # Mover é idempotente: refaz para TODO cancelamento do lote, inclusive um já registrado numa execução que
        # caiu antes de mover (o NSU não avançou e o lote veio de novo).
        for chave in deste_lote:
            self.estado.resolver_resumo(cnpj, chave)                     # resumo de nota cancelada não é pendência
            try:
                mover_para_canceladas(empresa.pasta, chave)
            except OSError as e:
                res.avisos.append(f'cancelamento de {chave}: não consegui mover o arquivo ({e}) — mover à mão')
            if chave not in ja_vistas:
                res.canceladas += 1

    # --- 2: Ciência da Operação e download pela chave ---------------------------------------------------------------
    def manifestar_e_baixar(self, empresa: Empresa, cliente: ClienteDistribuicao,
                            manifestacao: Optional[ClienteManifestacao], res: ResultadoEmpresa) -> None:
        cnpj = empresa.cnpj
        if 'nfe' in res.bloqueado:                                       # acabou de levar 656: não insiste
            return
        if manifestacao is not None:
            sem_ciencia = [ch for ch, info in self.estado.resumos(cnpj).items()
                           if not info.get('ciencia') and info.get('falhas_ciencia', 0) < 3]
            sem_ciencia = sem_ciencia[:self.cfg.max_ciencias_por_execucao]
            for i in range(0, len(sem_ciencia), ClienteManifestacao.POR_LOTE):
                lote = sem_ciencia[i:i + ClienteManifestacao.POR_LOTE]
                try:
                    retornos = manifestacao.ciencia(cnpj, lote, self.estado.proximo_id_lote())
                except ErroSefaz as e:                                   # lote recusado: os downloads seguem
                    res.avisos.append(f'lote de Ciência recusado: {e}')
                    break
                for r in retornos:
                    if r.registrado:
                        self.estado.marcar_ciencia(cnpj, r.chave, self.relogio())
                        res.ciencias += 1
                    else:                                                # depois de 3 recusas, sai da fila
                        self.estado.contar_falha_ciencia(cnpj, r.chave)
                        res.avisos.append(f'ciência da NF-e {r.chave} não registrada: [{r.cstat}] {r.motivo}')
        com_ciencia = [ch for ch, info in self.estado.resumos(cnpj).items()
                       if info.get('ciencia') and info.get('downloads', 0) < 3]
        for i, chave in enumerate(com_ciencia[:self.cfg.max_downloads_por_chave]):
            if i:
                self.dormir(self.cfg.pausa_entre_chamadas)
            ret = cliente.consultar(cnpj, empresa.codigo_uf, chave=chave)
            if ret.cstat == CONSUMO_INDEVIDO:
                res.avisos.append('NF-e: consumo indevido (656) ao baixar pela chave — o resto fica para depois')
                return
            antes = res.nfe
            if ret.cstat == DOCUMENTOS_LOCALIZADOS and ret.docs:
                self._processar(empresa, ret.docs, res)
                res.baixadas_por_chave += res.nfe - antes
            if res.nfe == antes:                                         # não veio o procNFe: conta a tentativa
                self.estado.contar_download(cnpj, chave)
                if self.estado.resumos(cnpj).get(chave, {}).get('downloads', 0) >= 3:
                    res.avisos.append(f'NF-e {chave}: XML completo ainda indisponível após 3 tentativas '
                                      f'([{ret.cstat}] {ret.motivo}) — conferir no portal')

    # --- uma empresa -----------------------------------------------------------------------------------------------
    def coletar(self, empresa: Empresa, abrir: Abridor, res: ResultadoEmpresa) -> None:
        with abrir(empresa) as (transporte, assinador):
            for servico in self.cfg.servicos:
                try:
                    cliente = ClienteDistribuicao(servico, self.cfg.ambiente, transporte)
                    cliente.dormir = self.dormir
                    self.distribuir(empresa, servico, cliente, res)
                    if servico == 'nfe':
                        manif = (ClienteManifestacao(self.cfg.ambiente, transporte, assinador)
                                 if self.cfg.manifestar_ciencia and assinador else None)
                        if manif is not None:
                            manif.dormir = self.dormir
                        self.manifestar_e_baixar(empresa, cliente, manif, res)
                except Exception as e:                                   # um serviço falhou: o outro segue
                    log.warning('   %s %s: %s', empresa.razao, NOME_SERVICO[servico], e)
                    res.erros.append(f'{NOME_SERVICO[servico]}: {type(e).__name__}: {e}')
        res.pendentes = len(self.estado.resumos(empresa.cnpj))


def abridor_mtls(certificados: dict[str, CertificadoA1], senhas: SenhaProvider) -> Abridor:
    """Produção: mTLS com o A1 de cada empresa; o assinador usa o mesmo certificado (só para a Ciência)."""
    @contextlib.contextmanager
    def abrir(empresa: Empresa):
        cert = certificados.get(empresa.cnpj)
        if cert is None:
            raise RuntimeError('sem certificado A1 válido')
        senha = senhas.senha(empresa.cnpj)
        with sessao_mtls(cert, senha) as sess:
            # Cadeia ICP-Brasil para conferir o servidor da SEFAZ, se o bundle padrão (certifi) não a tiver.
            # A verificação nunca é desligada.
            if os.environ.get('DFE_CA_BUNDLE'):
                sess.verify = os.environ['DFE_CA_BUNDLE']
            yield TransporteRequests(sess), (lambda el: assinar_elemento(el, cert, senha))
    return abrir


def executar(cfg: Config, empresas: list[Empresa], abrir: Abridor, certificados: Optional[dict] = None,
             vencidos: Optional[dict] = None, resultados: Optional[list] = None,
             dormir: Callable[[float], None] = time.sleep, relogio: Callable[[], dt.datetime] = _agora) -> list[Path]:
    """Roda o processo para a lista de empresas e devolve os relatórios (um por responsável)."""
    from .relatorio import gerar_relatorio
    estado = Estado(cfg.pasta_estado)
    estado.conferir_ambiente(cfg.ambiente)
    coletor = Coletor(cfg, estado, dormir, relogio)
    resultados = [] if resultados is None else resultados
    for i, empresa in enumerate(empresas):
        if i:
            dormir(cfg.pausa_entre_empresas)
        res = ResultadoEmpresa(empresa)
        resultados.append(res)
        if certificados is not None:
            cert, venc = certificados.get(empresa.cnpj), (vencidos or {}).get(empresa.cnpj)
            res.certificado = situacao_do_certificado(cert, venc, cfg.aviso_certificado_dias)
        try:
            empresa.pasta = empresa.pasta or cfg.pasta_saida / nome_seguro(f'{empresa.codigo} - {empresa.razao}')
            coletor.coletar(empresa, abrir, res)
        except Exception as e:                                           # falha isolada: a próxima empresa segue
            log.warning('   %s: %s', empresa.razao, e)
            res.erros.append(f'{type(e).__name__}: {e}')
            res.pendentes = len(estado.resumos(empresa.cnpj))
        log.info('[%d/%d] %s %s: %d NF-e, %d resumo(s), %d CT-e, %d evento(s), %d cancelada(s)%s%s',
                 i + 1, len(empresas), empresa.codigo, empresa.razao, res.nfe, res.resumos, res.cte, res.eventos,
                 res.canceladas, f', {res.pendentes} resumo(s) sem XML' if res.pendentes else '',
                 f', {len(res.erros)} erro(s)' if res.erros else '')
    agora = relogio().astimezone()
    relatorios = []
    for resp in sorted({r.empresa.responsavel for r in resultados}):
        do_resp = [r for r in resultados if r.empresa.responsavel == resp]
        nome = f'NF-e e CT-e {nome_seguro(resp)} {agora:%Y-%m-%d %H%M}.xlsx'
        try:                                                             # um relatório travado não derruba os outros
            relatorios.append(gerar_relatorio(do_resp, estado, cfg.pasta_saida / '_relatorios' / nome))
        except Exception as e:
            log.error('relatório de %s não foi gerado: %s: %s', resp, type(e).__name__, e)
    return relatorios
