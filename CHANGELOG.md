# Changelog

Todas as mudanças relevantes feitas nesta evolução do `instagram_monitor` (branch `feat/web-dashboard-redesign`, PR [#177](https://github.com/misiektoja/instagram_monitor/pull/177)) estão registradas neste arquivo.

O formato segue a convenção [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/).

---

## [Não lançado]

### Adicionado
- **Etapa 1 — Base Consolidada Ativa, Score de Confiança, Cobertura Média & Guia do Modo Browser:**
  - Novo escopo padrão **`Base Consolidada Ativa`** (`scope=consolidated`) em `/api/follow-analysis/<username>` e na exportação CSV, mantendo perfis `Ativo Confirmado` + `Em Observação (3–4x)` e excluindo remoções confirmadas (100%) e prováveis unfollows (`5x+` ausentes, >99,5% de certeza).
  - Cálculo de cobertura média real das varreduras REST (`scan_stats` na Timeline + fallback retroativo) e bloco **Confiabilidade e Cobertura dos Dados** na Análise de Seguidores e nas Mudanças de Follow (exibindo ativos, em observação, prováveis unfollows, removidos confirmados e % de certeza estatística).
  - Novo endpoint `GET /api/browser-source/status` e card interativo em **Configurações → Conexão com Instagram** validando ao vivo prontidão do Playwright e compatibilidade de TLS/fingerprint (`curl_cffi` + navegador simulado) antes de ativar o modo `Browser`.
- **Interface 100% em Português (PT-BR) por padrão** com alternador instantâneo e reversível `🇧🇷 Português (BR)` ↔ `🇺🇸 English` na barra lateral e em Configurações (`WEB_DASHBOARD_LANGUAGE`), incluindo tradução em tempo de renderização dos logs (Sessão ao Vivo, Atividade Recente e Histórico Salvo) sem alterar os arquivos `.log` no disco.
- **Cores e setas distintas nos selos da Watchlist** (modos escuro e claro):
  - `⇄ Mútuo` (verde esmeralda);
  - `→ Segue o alvo` (âmbar/dourado);
  - `← Alvo segue` (azul celeste);
  - `✕ Deixou de seguir` / `✕ Alvo deixou de seguir` (vermelho coral);
  - `🚫 Ambos removidos (ou bloqueado)` (carmim).
- **Tradução completa da tela de Watchlist**, alertas detectados, tooltips multilinha, modal de Histórico do Perfil (`Handle Lifecycle`) e prefixos duplos `[alvo] [WATCHLIST]` na Atividade Recente.
- **Recarregamento automático de templates Flask (`TEMPLATES_AUTO_RELOAD = True`)** para refletir edições em `templates/index.html` sem precisar reiniciar o servidor.

---

## [2026-12-27] — Precisão em Logs Parciais & Watchlist Visual

### Corrigido (`7c33dcf`)
- **Supressão de falsos positivos em listas parciais REST:** `compare_and_log_follower_changes` passou a detectar listas parciais (`len < reported_count - 10` via `PaginatedUsernameResult.reported_count`), suprimindo omissões parciais e perfis já rastreados que retornam na janela do REST, registrando apenas perfis realmente inéditos.
- **Registro garantido de toda comparação:** comparações completas (mesmo com `0` mudanças), parciais e de `Selective Check` agora sempre gravam uma linha de resumo clara no arquivo `.log` e no Activity Log.
- **Histórico Salvo (`get_persisted_history`) completo:** janela de leitura ampliada de `6.000` para `50.000` linhas, promoção automática de blocos de comparação sem alteração de contagem, flush de blocos finais sem `Timestamp:` e detecção retroativa de saves parciais (`actual (X)` menor que o total oficial).

### Adicionado (`87a8c04`)
- **Watchlist com datas, avatar do alvo e indicador unificado de remoção mútua/bloqueio:**
  - Exibição da foto de perfil circular do alvo junto a cada chip de relacionamento (`⇄ Mutual`, `🚫 Both removed (or blocked)`, `→ Follows`, `← Followed by`) com data/hora de início ou remoção.
  - Disparo de alertas da Watchlist também em coletas parciais REST (`_harvest_partial_follow_timeline`) e por ausência consecutiva (`5+` varreduras substanciais, com deduplicação).
  - Mini-avatares nos cards de alertas detectados e respeito integral a `PRIVACY_SUBSTITUTIONS`.

### Corrigido (`0b16ec4`)
- **Revisão de código da PR #177:**
  - Confirmação de re-follow somente após remoção confirmada (evitando falsos re-follows em omissões parciais REST);
  - Parsing de horários `12h` e layout dos logs em Tendências Históricas (`build_target_trends`);
  - Ordenação global cronológica em Histórico Salvo multi-alvo/multi-fonte.

---

## [2026-12-26] — Inicialização Pausada, Selective Check & Estabilidade 429

### Adicionado (`36c5b0a`)
- **Modo Pausado por padrão no Web Dashboard (`STANDBY / PAUSED`):** 0 requisições enviadas ao Instagram ao abrir o painel até o usuário clicar em Iniciar ou fazer uma checagem manual.
- **Selective Check (Checagem Seletiva):** escolha granular de escopo por alvo (apenas seguidores, apenas seguindo, stories, posts/reels ou perfil) sem disparar varredura completa desnecessária.
- **Resiliência contra `HTTP 429` em modo single-target:** mantém o Web Dashboard vivo e acessível em vez de encerrar o processo ao receber rate limit.

---

## [2026-12-22] — Redesign Completo do Web Dashboard & Linha do Tempo

### Adicionado (`33e0b47`)
- **Redesign completo do Web Dashboard** com modos Simples (`User`) e Avançado (`Config`), temas Escuro e Claro, barra de progresso ao vivo de downloads (`% Downloading Followers/Following`) e presets de segurança da conta (`Ultra Safe`, `Balanced`, `Frequent`).
- **Linha do Tempo de Follows (`Follow Timeline`):** rastreamento persistente por conta (`instagram_<user>_follow_timeline.json`) com `first_seen`, `last_seen`, `seen_count`, histórico de eventos (`first_seen`, `added`, `removed`, `re_added`), modal de Ciclo de Vida do Perfil e detecção de prováveis unfollows por ausência em `5+` varreduras substanciais.
- **Inspetor de Mudanças (`Follow Changes`) e balõezinhos `[+N]` `[-M]`:** hover card com reciprocidade (segue de volta / alvo também segue), modal completo de adicionados/removidos e controle de marco inicial (**Cutoff** manual ou automático em snapshot completo).
- **Watchlist e Alertas:** cadastro persistente de perfis vigiados (`instagram_monitor_watchlist.json`) com notificações no navegador, alertas de follow/unfollow, marcações em posts e menções na bio.
- **Análise de Seguidores (`Follow Analysis`):** separação entre *Não Seguem de Volta*, *Fãs* e *Mútuos*, nos modos *Acumulado* e *Último Snapshot*, com exportação CSV.
- **Tendências Históricas (`Historical Trends`):** gráficos de evolução de seguidores/seguindo extraídos diretamente dos logs locais.
- **Galeria de Mídia & Cache Local de Avatares:** captura e cache local da primeira foto de perfil vista de cada conta (sem requisições extras à API), servida por URL opaca `/media/<token>`.
- **Modo Visualização Offline (`--web-dashboard-offline`):** abre todo o painel em modo somente leitura com zero chamadas ao Instagram.
- **Deduplicação na paginação REST (`PaginatedUsernameResult`):** evita duplicatas de paginação e protege contra baselines encolhidos (`reject_shrinking_username_baseline`).
- **Suíte de testes automatizados:** mais de 2.500 testes cobrindo endpoints do dashboard, análise de seguidores, timeline, watchlist, segurança de conta e E2E em Chromium.
