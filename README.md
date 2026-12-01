# Robô NF-e e CT-e — coleta pela distribuição da SEFAZ

Baixa, para cada empresa da carteira, **toda NF-e e todo CT-e em que o CNPJ dela aparece**: as notas de compra
(entradas), os resumos das que ainda não têm o XML liberado, os CT-e de frete que ela paga, os eventos
(cancelamentos, cartas de correção) e, quando distribuídas, as notas que ela mesma emitiu. Organiza tudo na pasta do
cliente, no mês da emissão, e entrega um Excel por responsável com o que chegou e o que ainda está pendente.

Sem navegador e sem robô de tela: só os web services oficiais do Ambiente Nacional, com o certificado A1 de cada
empresa (mTLS). É o irmão do [robô de NFS-e](https://github.com/DiogusVincere/robo-nfse): usa o **mesmo
`empresas.json`**, a **mesma variável de senha** do certificado e a **mesma árvore de pastas** (`NFE/<ano>/<MM-AAAA>/`).

## O que é coletado

| Documento | Web service | Como chega | Onde fica |
|---|---|---|---|
| NF-e em que a empresa é **destinatária** | NFeDistribuicaoDFe | XML completo (`procNFe`) ou **resumo** (`resNFe`) até haver manifestação | `Entradas/NF-e/Autorizadas`, `Canceladas`, `Denegadas` e `Resumos sem XML completo` |
| NF-e **emitida** pela empresa | NFeDistribuicaoDFe | XML completo, quando a SEFAZ distribui ao emitente | `Saídas/NF-e/…` |
| NF-e em que a empresa é **transportadora** ou **autorizada** (`autXML`) | NFeDistribuicaoDFe | XML completo | `Outras NF-e/Transportadora` ou `Terceiro` |
| **Eventos** de NF-e (cancelamento, CC-e, manifestações) | NFeDistribuicaoDFe | `procEventoNFe` ou `resEvento` | `Eventos/NF-e` |
| CT-e e CT-e OS em que a empresa é **tomadora** (paga o frete) | CTeDistribuicaoDFe | XML completo (`procCTe`) | `CT-e/Tomados/…` |
| CT-e em que a empresa é remetente, destinatária, expedidora ou recebedora sem pagar | CTeDistribuicaoDFe | XML completo | `CT-e/Outros participantes/…` |
| CT-e emitido pela empresa (transportadora) | CTeDistribuicaoDFe | XML completo | `CT-e/Emitidos/…` |
| **Eventos** de CT-e | CTeDistribuicaoDFe | `procEventoCTe` | `Eventos/CT-e` |
| NFS-e (tomadas e prestadas) | — | — | no [robô de NFS-e](https://github.com/DiogusVincere/robo-nfse) |

**O que não existe por distribuição** (e por isso não está aqui): NFC-e (modelo 65, a nota do consumidor não é
distribuída ao comprador), MDF-e, NF3-e (energia), NFCom (comunicação) e BP-e. Um documento de tipo que o robô não
conhece não é perdido: vai para `_estado/nao_reconhecidos/` e aparece como aviso no relatório.

## Como funciona

1. **Distribuição por NSU, incremental.** O robô guarda o último NSU de cada empresa em cada serviço e pede só o que
   veio depois, em lotes de até 50 documentos, até a fila esvaziar. O NSU só avança depois que o lote foi gravado.
2. **Regra de 1 hora da SEFAZ.** Quando a fila esvazia (cStat 137, ou `ultNSU = maxNSU`), a SEFAZ exige uma hora até
   a próxima consulta daquele CNPJ; quem desobedece leva **656 – Consumo Indevido** e fica bloqueado. O robô guarda
   essa janela por serviço e CNPJ e, na execução seguinte, pula quem ainda está dentro dela, com o horário no
   relatório. Se mesmo assim a SEFAZ responder 656, o robô para aquele serviço e espera a hora.
3. **Papel da empresa em cada documento.** Pela posição do CNPJ no XML: destinatária (entrada), emitente (saída),
   transportadora, autorizada; no CT-e, tomadora pelo `toma3`/`toma4` (ou `toma` no CT-e OS).
4. **Cancelamento.** O evento move a nota já gravada de `Autorizadas/` para `Canceladas/` e fica guardado, para a
   nota que chegar **depois** do evento já nascer cancelada. Carta de correção e manifestação não cancelam.
5. **Resumos e Ciência da Operação.** Quando a empresa é destinatária e ainda não se manifestou, a SEFAZ entrega só o
   resumo (`resNFe`). O XML completo é liberado depois de uma manifestação. Com `--manifestar-ciencia`, o robô
   registra a **Ciência da Operação** (evento 210210, assinado com o A1 da empresa), baixa cada nota pela chave
   (`consChNFe`) e apaga o resumo. **Sem a opção, ele não manifesta nada**: os resumos ficam na aba *Pendências*.
6. **Falha isolada.** Erro numa empresa, ou num dos serviços dela, vira pendência no relatório; o robô segue.
   Documento que não dá para ler ou gravar (arquivo travado, chave inválida) vai para `_estado/nao_reconhecidos/`
   com aviso, e a fila do NSU continua andando. Erro de certificado (TLS) falha na hora, sem esperar à toa.
7. **Sem insistir.** Depois de um 656, o robô não manifesta nem baixa nada daquela empresa até a hora passar; Ciência
   recusada 3 vezes e download que não vem em 3 tentativas saem da fila e vão para a aba *Pendências*.

### Sobre a Ciência da Operação

É um evento **informativo**: diz à SEFAZ que a empresa sabe que a nota existe, sem confirmar nem negar a operação.
Mesmo assim, é um registro em nome da empresa, por isso fica **desligado por padrão** e precisa ser pedido
explicitamente. As manifestações conclusivas (Confirmação 210200, Desconhecimento 210220, Operação não Realizada
210240) são decisão do contador com o cliente e **não existem neste robô**.

## Demonstração offline

```
pip install -r requirements.txt
python -m robo_dfe --demo --saida ./demo
python -m robo_dfe --demo --saida ./demo                         # segunda vez: nada repetido (NSU)
python -m robo_dfe --demo --saida ./demo --manifestar-ciencia    # os resumos viram NF-e completas
```

A demonstração usa uma **SEFAZ simulada** que recebe os **mesmos bytes SOAP** que a de verdade e responde no mesmo
leiaute. Assim, o que roda é o código real de montagem do pedido, leitura do retorno, `docZip` (gzip + base64), NSU,
regra de 1 hora e assinatura da Ciência. A simulada **confere a assinatura** (digest e valor) do envEvento
destacado do SOAP, como a SEFAZ faz, e rejeita com 297 o que não bate. Quatro empresas fictícias, dois meses de
notas de fornecedores, um terço delas só como resumo, CT-e tomados e não tomados, uma carta de correção, um
cancelamento de NF-e e um de CT-e. Os certificados da demonstração são autoassinados, gerados numa pasta temporária
e apagados no fim. Na demonstração, a "1 hora" vira zero, para dar para rodar várias vezes seguidas.

```
[1/4] 200 Comércio Exemplo A Ltda: 9 NF-e, 4 resumo(s), 7 CT-e, 3 evento(s), 2 cancelada(s), 4 resumo(s) sem XML
[2/4] 201 Comércio Exemplo B Ltda: 7 NF-e, 3 resumo(s), 6 CT-e, 3 evento(s), 2 cancelada(s), 3 resumo(s) sem XML
...
```

Com `--manifestar-ciencia`, a terceira execução registra a Ciência dos resumos, baixa cada um pela chave e zera a
lista de pendências.

O que fica em `./demo`:

```
demo/
├── 200 - Comércio Exemplo A Ltda/NFE/2026/10-2026/
│   ├── Entradas/NF-e/Autorizadas/            Fornecedor - NF 37527 - <chave>.xml
│   ├── Entradas/NF-e/Canceladas/
│   ├── Entradas/NF-e/Resumos sem XML completo/
│   ├── CT-e/Tomados/Autorizados/             Transportadora - CT 2809 - <chave>.xml
│   ├── CT-e/Outros participantes/Autorizados/
│   └── Eventos/NF-e/                         110111 Cancelamento - <chave>-1.xml
├── _estado/estado.json                       NSU, janela de 1 hora, resumos, cancelamentos
└── _relatorios/NF-e e CT-e Analista 1 <data hora>.xlsx
```

## Uso real

```
python -m robo_dfe --empresas empresas.json --certificados ./certificados --saida ./saida
```

| Opção | Para quê |
|---|---|
| `--so nfe` / `--so cte` | Só um dos serviços (padrão: os dois) |
| `--responsavel "Nome"` | Só as empresas daquela pessoa |
| `--manifestar-ciencia` | Registra a Ciência da Operação nos resumos e baixa o XML completo |
| `--homologacao` | Ambiente de homologação da SEFAZ (para validar a instalação com um certificado real). Tudo vai para `<saida>/HOMOLOGACAO/`, com estado próprio: o NSU de teste nunca adianta o de produção, e um estado de um ambiente recusa rodar no outro |

**`empresas.json`**: o mesmo do robô de NFS-e (ver [`exemplos/empresas.exemplo.json`](exemplos/empresas.exemplo.json)).
O código IBGE do município dá a UF, que vai no `cUFAutor` do pedido.

**Senha de cada certificado**: variável de ambiente `DFE_PFX_SENHA_<CNPJ>`; se não houver, vale a
`NFSE_PFX_SENHA_<CNPJ>` do robô de NFS-e, para o escritório configurar cada senha uma vez só. Nenhuma senha fica em
arquivo, código ou log.

**Pasta de certificados**: qualquer árvore de subpastas com `.pfx`. O CNPJ é lido **de dentro** do certificado (CN
`RAZÃO:CNPJ` ou `otherName` ICP-Brasil). De cada empresa, vale o certificado válido que vence por último. O caminho
só define a ordem das senhas a tentar, e cada senha distinta é tentada uma vez por arquivo. A aba *Empresas* mostra
"válido até…", "vence em … — renovar" (30 dias) ou "VENCIDO em … — renovar".

**Cadeia da SEFAZ**: o servidor da SEFAZ é sempre conferido. Se o bundle padrão de autoridades não tiver a
cadeia ICP-Brasil, aponte `DFE_CA_BUNDLE` para um `.pem` com ela; a verificação nunca é desligada.

**Agendamento**: por causa da regra de 1 hora, rodar de hora em hora (Agendador de Tarefas do Windows, cron ou n8n)
é seguro: quem ainda está na janela é pulado sem consultar.

## Relatório

Um Excel por responsável, a cada execução, com três abas:

| Aba | Conteúdo |
|---|---|
| **Empresas** | NF-e, resumos, CT-e, eventos e cancelamentos novos; Ciências registradas; baixadas pela chave; total de resumos sem XML; situação do certificado; avisos (janela de 1 hora, 656, teto); erros |
| **Documentos** | Um documento por linha: tipo, papel, modelo, série, número, chave, emissão, emitente, destinatário/tomador, valor, ICMS, **IBS e CBS** (quando a nota já traz o grupo `IBSCBSTot`), CFOP do CT-e, evento, situação, NSU e o arquivo gravado |
| **Pendências** | Toda NF-e que ainda só tem resumo (de qualquer execução), com o que fazer: manifestar, aguardar o download ou conferir no portal |

## Segurança do certificado

- A chave privada só existe em PEM temporário durante a sessão mTLS (permissão 600) e é apagada ao sair, mesmo com erro.
- A assinatura da Ciência é XMLDSig enveloped, RSA-SHA1, C14N inclusivo, `Reference URI="#ID…"` e `Signature` sem
  prefixo, como o leiaute da NF-e pede. O `envEvento` é montado e assinado **como documento próprio** e só depois
  entra no envelope SOAP; assinar já dentro do envelope poria o namespace do SOAP no digest (rejeição 297).
- Nada do certificado entra em log ou no relatório.
- XML lido com parser sem entidades externas e sem rede. Arquivo gravado em `.tmp` e trocado no fim: uma queda no
  meio não deixa XML pela metade.

## Arquitetura

| Módulo | Conteúdo |
|---|---|
| `util.py` | Competência, leitura tolerante de XML por nome local, Decimal, nomes de arquivo, CNPJ, dígito da chave, UF |
| `modelos.py` | `Empresa`, `Config`, `Documento` (o mesmo formato para NF-e, resumo, CT-e e eventos) |
| `certificado.py` | `SenhaProvider`, `ler_certificado`, `certificados_por_cnpj`, `sessao_mtls`, `assinar_elemento`, `verificar_assinatura` |
| `sefaz.py` | `ClienteDistribuicao` (NF-e e CT-e: por NSU, por NSU exato, por chave), `ClienteManifestacao` (só 210210), SOAP 1.2, novas tentativas para o que é passageiro, `ErroSefaz` para recusa |
| `leitura.py` | `docZip` → `Documento`: `procNFe`, `resNFe`, `procEventoNFe`, `resEvento`, `procCTe`, `procCTeOS`, `procEventoCTe`; papel da empresa; cancelamentos |
| `estado.py` | NSU, janela de 1 hora, resumos pendentes, cancelamentos, lote de eventos — JSON com gravação atômica |
| `organizacao.py` | Pasta de cada documento, nome do arquivo, sem sobrescrever, resumo substituído pelo completo, mover para canceladas, caminho longo no Windows |
| `orquestrador.py` | `Coletor` (distribuir, manifestar e baixar), `executar`, `abridor_mtls` |
| `relatorio.py` | O Excel de três abas |
| `demo.py` | `SefazSimulada`, geradores de XML fictícios, `demonstracao` |
| `cli.py` | Linha de comando (`python -m robo_dfe`) |

O transporte HTTP é separado do protocolo (`Transporte.post`): em produção é uma sessão `requests` com mTLS; na
demonstração e nos testes, a SEFAZ simulada. O código que monta e lê o SOAP é o mesmo nos três casos.

## Testes

```
python -m unittest discover -s tests -t . -v
```

62 testes, sem rede, em pastas temporárias:

| Arquivo | Cobre |
|---|---|
| `test_leitura.py` | NF-e de entrada, saída, transportadora e terceiro; IBS/CBS presentes e ausentes; situação pelo cStat; resumo com nº e série tirados da chave; eventos (cancelamento, substituição, CC-e que não cancela, resumo de evento); CT-e com tomador remetente, destinatário, `toma4` e emitente; `docZip` com e sem gzip; tipo desconhecido |
| `test_sefaz.py` | Pedido de distribuição da NF-e e do CT-e (namespaces, versão, NSU com 15 dígitos, `consNSU`, `consChNFe`), leitura do retorno, fila vazia, SOAP Fault, novas tentativas e desistência, lote da Ciência (Id, `cOrgao` 91, limite de 20, assinatura conferida no envEvento destacado), retorno dos eventos (135, 573, rejeição) |
| `test_certificado.py` | CNPJ pelo CN e pelo `otherName`, escolha do que vence por último, vencidos, uma abertura por `.pfx`, senha `DFE_`/`NFSE_`, situação, PEM apagado, assinatura e adulteração |
| `test_estado_e_pastas.py` | NSU que não volta, janela de 1 hora, ciclo do resumo, persistência e gravação atômica; competência; pasta do mês reaproveitada; subpastas; nome do arquivo; sem sobrescrever; resumo substituído; cancelamento movido; caminho longo |
| `test_robustez.py` | Erro de TLS falha na hora (sem esperar), nada de Ciência nem download depois de um 656, Ciência recusada sai da fila depois de 3 vezes, lote de Ciência recusado não impede os downloads, download que volta só o resumo conta a tentativa, documento que não grava vai para quarentena e a fila anda, cancelamento registrado mas não movido é refeito, competência pela chave, chave inválida recusada, gravação atômica, entrada própria (tpNF 0), nome do tomador no `toma4`, XML com entidade externa não resolvida, estado de um ambiente só |
| `test_orquestrador.py` | Contra a SEFAZ simulada: primeira execução completa, regra de 1 hora (nenhuma chamada dentro da janela), 656, teto de consultas, Ciência e download pela chave, cancelamento que chega depois da nota, documento desconhecido guardado, falha isolada, um serviço só, relatório; a demonstração três vezes; a linha de comando |

## Limitações

- **Validar em homologação antes da produção.** O protocolo segue os manuais e foi exercitado contra a SEFAZ
  simulada, mas esta versão ainda não rodou contra a SEFAZ real (exige o A1 de uma empresa). Rode primeiro com
  `--homologacao` e um certificado real.
- **Certificado de cada empresa.** A distribuição só atende o CNPJ (ou a mesma raiz) do certificado; não há
  procuração do contador neste serviço.
- **Janela de 90 dias para o XML completo.** A SEFAZ só libera o download pela chave de notas recentes; resumo muito
  antigo pode ficar indisponível ("conferir no portal").
- **Saídas.** As notas que a própria empresa emite vêm do sistema emissor dela; pela distribuição, o robô organiza as
  que a SEFAZ entregar.
- **Uma execução por vez.** Não rode duas instâncias na mesma pasta de saída ao mesmo tempo (o estado não tem trava).
- **Chave privada em arquivo temporário.** Durante a sessão mTLS, a chave fica num PEM temporário que é apagado no
  fim; um desligamento abrupto no meio pode deixá-lo na pasta temporária do usuário (`mtls_*`). Rode o robô com um
  usuário de serviço próprio.
- **Sem DANFE/DACTE em PDF.** O robô guarda o XML, que é o documento fiscal; a impressão é do sistema contábil.

## Licença

[MIT](LICENSE).
