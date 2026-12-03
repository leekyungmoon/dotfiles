# tmux 창 탭의 AI agent 상태 표시

## 목적

tmux 창마다 돌고 있는 Claude Code, Codex, Copilot CLI가 지금 무엇을 하는지
상태줄의 창 탭에서 바로 보이게 한다. 창을 하나씩 열어 보지 않아도 내 답을
기다리는 agent를 찾을 수 있다.

```text
 ⏳1 vcv-review ▕ 🙋2 ws-lead ▕ 💤3 sim ▕ 4 shell
```

| 표시 | 뜻 |
| --- | --- |
| 🙋 | 승인이나 답을 기다림 |
| ⏳ | 작업 중 |
| 💤 | 끝나고 다음 지시를 기다림 |
| (없음) | agent가 없는 창 |

탭 색은 agent 종류를 나타낸다. Claude Code는 주황, Codex는 초록, Copilot
CLI는 보라이다. 선택된 창은 탭 배경에, 나머지 창은 번호에 그 색이 칠해진다.

**한 창에 pane이 여러 개일 때**는 그 창의 agent pane 가운데 가장 급한 것
하나를 보여 준다(🙋 > ⏳ > 💤). 색도 그 pane의 agent 색이다. agent가 아닌
pane(zsh, ssh 등)은 판단에서 빠지고 화면도 읽지 않는다.

## 동작

- 표시 자리는 upstream(wookayin/dotfiles)이 `tmux/statusbar.tmux`에 넣은 훅이다.
  upstream은 PATH에 있는 비공개 `tmux-agent-update`를 찾지만, 여기서는
  같은 이름의 스크립트를 `tmux/`에 함께 둔다. 설치만 하면 켜진다.
- 상태줄은 매 `status-interval`(1초)마다 `tmux/tmux-agent-update`를
  실행한다. 이 셸 스크립트가 호출을 걸러, 실제 확인은
  `TMUX_AGENT_SCAN_INTERVAL`초(기본 3초)에 한 번만 하고 동시에 두 번
  돌지 않게 한다.
- 확인은 `tmux/tmux_agent_update.py`가 한다.
  1. `list-panes`로 모든 세션의 pane과 그 앞단 프로그램을 본다.
  2. agent pane의 화면만 tmux 호출 한 번으로 읽는다.
  3. 창마다 `@agent_status_emoji`, `@agent_kind_color` 창 옵션을 바꾼다.
     바뀐 창만 고친다.
- 상태는 pane 제목과 화면 아래쪽 20줄의 문구로 판단한다.
  - 규칙은 agenmux의 `agents/claude.conf`, `agents/codex.conf`(MIT)를
    따른다. 예를 들어 `esc to interrupt`가 보이면 작업 중이고,
    `Do you want to proceed?`가 보이면 승인 대기다.
  - Copilot CLI는 참고할 규칙이 없어 추정한 패턴을 쓴다.
- 어떤 pane에도 키를 보내지 않는다.
- 상태 파일(stamp, lock, 마지막 표시)은 tmux 서버별로
  `$XDG_RUNTIME_DIR/tmux-agent-update-<uid>/`에 둔다.
  `XDG_RUNTIME_DIR`이 없으면 `/tmp`에 둔다.

## 끄기

```tmux
set -g @agent_status off
```

- **지금 서버만 끄기:** 위 옵션을 tmux 명령으로 설정한 뒤 설정을 다시 읽는다(prefix + r).
- **항상 끄기:** `tmux/tmux.conf`의 `run-shell '~/.tmux/statusbar.tmux'` 줄보다 위에
  위 한 줄을 넣는다.

끄면 상태줄 호출이 빠지고, 이미 붙은 표시도 모든 창에서 지워진다. 다시 켜려면
`set -g @agent_status on`으로 바꾸고 설정을 다시 읽는다.

## 확인

- `~/.tmux/tmux-agent-update --print`: pane마다 감지한 종류, 상태, 근거를
  보여 준다. 아무것도 바꾸지 않는다.
- `~/.tmux/tmux-agent-update --clear`: 모든 창의 표시를 지운다.

## 한계

- 상태줄에는 지금 접속한 세션의 창만 보인다. 다른 세션의 상태는 그 세션으로
  가야 보인다.
- 화면 문구로 추정하므로, Claude Code나 Codex가 업데이트로 화면 문구를 바꾸면
  틀릴 수 있다.

## 회귀시험

- `tests/unit/test_tmux_agent_update.py`: 종류·상태 판단, 여러 pane의 우선순위,
  바뀐 창만 고치는 계획.
- `tests/integration/test_tmux_agent_update.py`: 일회용 tmux 서버에 가짜
  Claude·Codex pane을 띄워 표시, 갱신 주기 제한, `--print`/`--clear`,
  상태줄 연결과 끄기를 확인한다.
