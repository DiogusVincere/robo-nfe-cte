# -*- coding: utf-8 -*-
"""Estado que sobrevive entre execuções, num JSON com gravação atômica:

  nsu          último NSU recebido por serviço e CNPJ — a distribuição é incremental
  proxima      quando a SEFAZ volta a aceitar consulta daquele serviço/CNPJ (fila vazia → 1 hora; 656 → 1 hora)
  resumos      NF-e que chegaram só como resumo (resNFe) e ainda não têm o XML completo, com a data da ciência
  canceladas   chaves canceladas já vistas (o evento vem UMA vez; a nota pode chegar depois dele)
  id_lote      contador dos lotes de evento enviados"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Optional


def _agora() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Estado:
    VAZIO = {'versao': 1, 'nsu': {}, 'proxima': {}, 'resumos': {}, 'canceladas': {}, 'id_lote': 0}

    def __init__(self, pasta: Path):
        pasta.mkdir(parents=True, exist_ok=True)
        self.arquivo = pasta / 'estado.json'
        self.dados = json.loads(self.arquivo.read_text('utf-8')) if self.arquivo.exists() else {}
        for k, v in self.VAZIO.items():
            self.dados.setdefault(k, json.loads(json.dumps(v)))

    def conferir_ambiente(self, ambiente: str):
        """O NSU de homologação não vale em produção (e vice-versa): um estado é de um ambiente só."""
        atual = self.dados.get('ambiente')
        if atual and atual != ambiente:
            nomes = {'1': 'produção', '2': 'homologação'}
            raise RuntimeError(f'{self.arquivo} é do ambiente de {nomes.get(atual, atual)}; use outra pasta para '
                               f'{nomes.get(ambiente, ambiente)}')
        if not atual:
            self.dados['ambiente'] = ambiente
            self.gravar()

    def gravar(self):
        tmp = self.arquivo.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.dados, ensure_ascii=False, indent=1, sort_keys=True), 'utf-8')
        tmp.replace(self.arquivo)

    # --- NSU e janela de consulta -----------------------------------------------------------------------------------
    @staticmethod
    def _k(servico: str, cnpj: str) -> str:
        return f'{servico}:{cnpj}'

    def ultimo_nsu(self, servico: str, cnpj: str) -> int:
        return int(self.dados['nsu'].get(self._k(servico, cnpj), 0))

    def guardar_nsu(self, servico: str, cnpj: str, nsu: int):
        """Nunca volta para trás."""
        k = self._k(servico, cnpj)
        self.dados['nsu'][k] = max(int(nsu), int(self.dados['nsu'].get(k, 0)))
        self.gravar()

    def proxima_consulta(self, servico: str, cnpj: str) -> Optional[dt.datetime]:
        v = self.dados['proxima'].get(self._k(servico, cnpj))
        return dt.datetime.fromisoformat(v) if v else None

    def pode_consultar(self, servico: str, cnpj: str, agora: Optional[dt.datetime] = None) -> bool:
        prox = self.proxima_consulta(servico, cnpj)
        return prox is None or (agora or _agora()) >= prox

    def aguardar(self, servico: str, cnpj: str, ate: dt.datetime):
        self.dados['proxima'][self._k(servico, cnpj)] = ate.isoformat(timespec='seconds')
        self.gravar()

    def liberar(self, servico: str, cnpj: str):
        if self.dados['proxima'].pop(self._k(servico, cnpj), None) is not None:
            self.gravar()

    # --- Resumos esperando o XML completo ---------------------------------------------------------------------------
    def resumos(self, cnpj: str) -> dict:
        return self.dados['resumos'].get(cnpj, {})

    def registrar_resumo(self, cnpj: str, chave: str, info: dict):
        atual = self.dados['resumos'].setdefault(cnpj, {}).get(chave, {})
        self.dados['resumos'][cnpj][chave] = {**info, 'ciencia': atual.get('ciencia'),
                                              'downloads': atual.get('downloads', 0),
                                              'falhas_ciencia': atual.get('falhas_ciencia', 0)}
        self.gravar()

    def marcar_ciencia(self, cnpj: str, chave: str, quando: Optional[dt.datetime] = None):
        if chave in self.resumos(cnpj):
            self.dados['resumos'][cnpj][chave]['ciencia'] = (quando or _agora()).isoformat(timespec='seconds')
            self.gravar()

    def contar_download(self, cnpj: str, chave: str):
        if chave in self.resumos(cnpj):
            self.dados['resumos'][cnpj][chave]['downloads'] = self.resumos(cnpj)[chave].get('downloads', 0) + 1
            self.gravar()

    def contar_falha_ciencia(self, cnpj: str, chave: str):
        """Ciência recusada para esta chave; depois de 3, ela sai da fila de manifestação (e não trava as outras)."""
        if chave in self.resumos(cnpj):
            info = self.dados['resumos'][cnpj][chave]
            info['falhas_ciencia'] = info.get('falhas_ciencia', 0) + 1
            self.gravar()

    def resolver_resumo(self, cnpj: str, chave: str):
        """O XML completo chegou: o resumo sai da lista de pendências."""
        if self.dados['resumos'].get(cnpj, {}).pop(chave, None) is not None:
            self.gravar()

    # --- Cancelamentos ----------------------------------------------------------------------------------------------
    def canceladas(self, cnpj: str) -> dict:
        return self.dados['canceladas'].get(cnpj, {})

    def registrar_canceladas(self, cnpj: str, chaves: dict):
        novas = {k: v for k, v in chaves.items() if k not in self.canceladas(cnpj)}
        if novas:
            self.dados['canceladas'].setdefault(cnpj, {}).update(novas)
            self.gravar()

    # --- Lotes de evento --------------------------------------------------------------------------------------------
    def proximo_id_lote(self) -> int:
        self.dados['id_lote'] = int(self.dados['id_lote']) + 1
        self.gravar()
        return self.dados['id_lote']
