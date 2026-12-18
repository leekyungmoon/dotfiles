# tmux 작업환경 자동 저장·복구

## 목적

PC 재부팅이나 예기치 않은 종료 이후에도 터미널 작업환경을 빠르게 다시
사용할 수 있도록, 작업 구성을 주기적으로 저장하고 데스크톱 로그인 시 자동
복구한다.

## 적용 구성

- **tmux-resurrect:** 세션·창·분할 화면 구성, 작업 디렉터리와 각 창에 보이는
  화면을 저장·복구한다. 스크롤백 전체는 저장하지 않는다. 창이 많고 스왑을 쓰는
  상태에서 1분마다 모든 창의 스크롤백을 읽으면, 단일 스레드인 tmux 서버가 저장할
  때마다 수 초씩 키 입력을 늦춘다.
- **tmux-continuum:** tmux 서버가 시작될 때 마지막 저장본을 자동 복구한다.
- **1분 주기 사용자 타이머** (`tmux-resurrect-autosave.timer`): 터미널을 닫아
  tmux에 접속한 화면이 없어도 1분마다 저장한다.
- **systemd 사용자 서비스** (`tmux.service`): Ubuntu 데스크톱 로그인 시 tmux를
  백그라운드로 시작한다.
- 로그인할 때 tmux가 데스크톱 화면·클립보드 정보를 받은 뒤 시작한다.
  로그인마다 그 정보를 다시 맞추므로, 복구된 창의 Codex·Claude에서도
  이미지 붙여넣기(`Ctrl+V`)가 동작한다(아래 "화면·클립보드 환경 변수").
- 모든 저장은 `tmux/resurrect-save` 하나를 거친다. lock으로 중복 저장을 막고,
  저장 hook이 실패하면 이전 저장본을 그대로 둔다. 새로 시작한 tmux 서버가
  마지막 저장본을 아직 복구하지 않았으면 저장하지 않는다(아래 "복구 전 저장
  보류"). PC를 끄는 중처럼 systemd가 pane의 프로그램을 멈추고 있을 때도
  저장하지 않는다(아래 "종료 중 저장 보류").
- 각 pane은 자기 systemd scope에서 실행된다(`bin/tmux-pane-scope`). 그래서
  pane의 프로그램이 쓰는 메모리가 tmux 서버의 몫으로 잡히지 않는다(아래
  "pane별 systemd scope").
- Codex·Claude는 실행 중인 프로세스에서 확인한 대화 ID만 저장하여 해당 대화를
  다시 연다(`tmux/resurrect-ai-session.py`, upstream 공식 post-save hook).
  확인되지 않은 ID는 추측하지 않고, 그 pane은 빈 shell로 복구한다.

파일 구성:

| 파일 | 역할 |
| --- | --- |
| `tmux/resurrect.conf` | plugin 선언과 옵션, 복구 전후 hook, pane scope hook, prefix + C-s 저장 키, `default-command` |
| `tmux/resurrect-save` | upstream `save.sh`를 lock·hook 검증·복구 전 저장 보류·종료 중 저장 보류와 함께 실행, 복구 hook(`--pre-restore`, `--pre-processes`, `--post-restore`) |
| `tmux/resurrect-ai-session.py` | 저장본의 AI pane 명령을 확인된 resume 명령으로 교체, 칸이 밀린 pane 줄 복원, 종료 중에 AI 대화가 빠진 저장본 폐기 |
| `tmux/resurrect-ai-recover` | 로그인 뒤 확인: 복구한 저장본의 Codex·Claude 대화가 실행 중인지 보고, 없는 것을 원래 pane에서 다시 실행(`--apply`) |
| `bin/tmux-pane-scope` | pane마다 별도 systemd scope로 옮김(tmux 서버와 메모리 계정 분리) |
| `bin/tmux-save-latency` | 자동 저장 중 tmux 서버 응답 지연 측정 |
| `systemd/user/tmux.service` | 로그인 시 `tmux/tmux-service-start`로 tmux 백그라운드 시작, 종료 시 저장 후 서버 종료 |
| `tmux/tmux-service-start` | 데스크톱 변수와 X 쿠키를 받은 뒤 tmux 시작(`--sync`: 로그인마다 갱신) |
| `systemd/user/tmux-gui-env.service` | 로그인마다 살아 있는 tmux의 화면·클립보드 변수 갱신 |
| `systemd/user/tmux-resurrect-autosave.{service,timer}` | 1분 주기 저장, 저장 뒤 남은 pane을 scope로 옮김 |
| `manifests/tmux-plugins.json` | TPM과 plugin의 고정 commit |

표의 경로는 저장소 checkout인 `~/.dotfiles` 기준이다. unit 파일은
`~/.config/systemd/user/`에 복사된다. 이미 있는
`~/.config/systemd/user/tmux.service.d/` drop-in은 건드리지 않는다.

plugin은 `${XDG_DATA_HOME:-$HOME/.local/share}/tmux/plugins`
(`TMUX_PLUGIN_MANAGER_PATH`)에, 저장본은
`${XDG_DATA_HOME:-$HOME/.local/share}/tmux/resurrect`에 둔다. 설치기는 plugin을
manifest의 commit 그대로 받는다.

### 화면·클립보드 환경 변수

- 문제: 로그인 직후 tmux가 `DISPLAY`만 가진 채 시작되면, GNOME이 조금 뒤에
  내보내는 `WAYLAND_DISPLAY`·`XAUTHORITY`가 없어서 복구된 모든 pane이
  Xwayland 인증 쿠키 없이 뜬다. GNOME에서 X11로 클립보드를 읽는 Codex의
  이미지 붙여넣기가 `X11 server connection timed out`으로 실패한다. Xwayland
  인증 파일은 로그인마다 이름이 바뀌는데 tmux는 로그아웃 뒤에도 살아 있을 수
  있어, 예전 경로를 받은 pane도 같은 문제가 생긴다.
- `tmux/tmux-service-start`(`tmux.service`의 ExecStart): 최대 20초 동안 세션
  변수를 기다린 뒤 그 값으로 tmux를 시작한다. 현재 쿠키만 이 display 번호에
  묶어 전용 파일 `~/.local/state/tmux/Xauthority`를 원자적으로 다시 만들고,
  pane에는 이 고정 경로를 `XAUTHORITY`로 준다. `XAUTHORITY` 없이 시작된
  프로세스를 위해 같은 항목을 `~/.Xauthority`에도 병합한다. 기다리는 동안
  사용자가 tmux를 먼저 띄웠으면 그 서버만 갱신하고 75로 실패 종료한다.
  그래야 systemd가 ExecStop(`kill-server`)으로 사용자 서버를 끄지 않는다.
- `tmux-gui-env.service`: 로그인마다 `tmux-service-start --sync`를 실행해 쿠키
  파일을 새로 만들고, 살아 있는 tmux의 전역 변수와 세션별
  `XAUTHORITY`·`WAYLAND_DISPLAY`·`DISPLAY` 덮어쓰기를 고친다.
- `tmux.conf`의 `update-environment`에는 `XAUTHORITY`가 없다(사라질 경로가
  세션에 고정되지 않도록). `bin/tmux-smart-paste`는 tmux 전역 환경의
  `XAUTHORITY`를 가져온다.
- 보안: `~/.local/state/tmux/Xauthority`와 `~/.Xauthority`에는 현재 X 쿠키가
  들어 있다(0600). 저장소에 넣지 않으며 설치기의 관리·백업 대상도 아니다.
  pane에서 `ssh -X`/`-Y`를 쓰면 실제 쿠키가 전달된다는 점에 주의한다.
- 확인: `systemctl --user show tmux-gui-env.service -p Result --no-pager`,
  `tmux show-environment -g | grep -E 'WAYLAND_DISPLAY|XAUTHORITY'`.
  실제 판정은 Codex pane에서 이미지 `Ctrl+V`.
- 회귀시험: `tests/integration/test_tmux_service_start.py`.

### pane별 systemd scope

- 문제: tmux는 모든 pane을 서버에서 fork하므로, pane에서 실행한 프로그램이 모두
  `tmux.service` cgroup에 속한다. 그러면 서버만 스왑에서 보호할 수 없고,
  메모리가 부족할 때 systemd-oomd가 cgroup 하나로 보고 tmux 전체를 멈춘다.
- `bin/tmux-pane-scope`는 pane마다 프로세스를 `app-tmuxpanes.slice` 아래의
  `tmux-pane-<pane 번호>-<pid>.scope`로 옮긴다. `tmux.service`의
  `MemoryLow=512M`은 이제 서버만 보호한다. 상위 slice에도 `memory.low`가 있어야
  효과가 있고, 그 설정에는 sudo가 필요하다.
- 옮기는 시점: 새 창·pane·세션은 만들어진 직후(`resurrect.conf`의 tmux hook)다.
  복구 때는 tmux-resurrect가 pane을 다 만든 뒤 그 안의 프로그램을 실행하기
  직전(`resurrect-save --pre-processes`)이다. 이미 할당된 메모리는 함께 옮겨지지
  않으므로 프로그램이 시작하기 전에 옮긴다. 놓친 것(respawn한 pane, pane을 떠난
  프로세스)은 복구 직후와 1분 자동 저장 때마다 `sweep`이 옮긴다.
- hook은 복구가 끝날 때까지 기다린다. 복구가 pane을 만드는 도중에는 옮기지
  않는다.
- `tmux.service`가 띄운 서버만 다룬다. 기본 socket을 쓰고, `tmux.service`의
  cgroup에 있고, 그 unit의 `INVOCATION_ID`를 가진 서버다. pane 안에서 띄운
  tmux나 시험용 서버는 건드리지 않는다. systemd가 없는 곳(macOS 등)에서는
  hook을 걸지 않는다.
- PC를 끌 때 이 scope들이 `tmux.service`와 함께 멈추므로 종료 저장은 보류한다
  (아래 "종료 중 저장 보류").
- 확인: `~/.dotfiles/bin/tmux-pane-scope status`의 `managed`와
  `panes_in_scopes`.
- 되돌리기: `resurrect.conf`의 pane hook과 `--pre-processes` hook,
  `tmux-resurrect-autosave.service`의 `ExecStartPost=` sweep을 지운다. 이미 옮긴
  pane은 그대로 동작하고, tmux를 다시 시작하면 새 pane은 다시 서버 cgroup에
  남는다.

### 설계상 선택

- **continuum 자체 자동 저장은 끈다** (`@continuum-save-interval 0`).
  tmux-resurrect는 plugin을 불러올 때 `@resurrect-save-script-path`를 자기
  `save.sh`로 다시 설정하므로, continuum 저장은 lock과 hook 검증을 우회한다.
  대신 사용자 타이머가 같은 wrapper로 1분마다 저장한다.
- **continuum은 `tmux.service`를 쓰거나 켜고 끄지 않는다.** continuum은
  `@continuum-boot`가 on이면 unit 파일이 없을 때 자체 unit을 쓰고
  `systemctl --user enable`을, off이면 plugin을 불러올 때마다
  `systemctl --user disable`을 실행한다. `resurrect.conf`는 설치된 unit이 있고
  이미 enable된 경우에만 on으로, 그 밖에는 off로 두어 두 동작이 모두 아무것도
  바꾸지 않게 한다. unit은 저장소의 정적 파일을 설치기가 관리한다.
- **그래픽 환경 변수:** unit에 `DISPLAY`를 고정하지 않는다. GNOME은 shell이
  뜬 뒤 `WAYLAND_DISPLAY`, `DISPLAY` 등을 systemd 사용자 관리자에 넣고, 그
  다음에 `graphical-session.target`에 도달한다. `tmux.service`는
  `After=graphical-session.target`으로 그 이후에 시작하므로 tmux 서버와
  로그인 때 복구되는 pane이 이 값을 물려받는다. `graphical-session-pre.target`
  뒤에만 두면 GNOME shell보다 먼저 시작해 복구된 pane에 이 값이 없을 수 있다.
  나중에 터미널에서 접속하면 tmux의 `update-environment`가 그 뒤에 만드는
  pane에 쓸 값을 갱신한다. 실제 22.04/24.04 Wayland 로그인에서 복구된 pane의
  `WAYLAND_DISPLAY`는 아직 확인하지 않았다(아래 상태 확인 참고).
- **서비스 PATH:** 두 unit의 `PATH`는 설치기 도구 디렉터리
  `~/.local/share/personal-dotfiles/bin`(fd shim, `fzf-preview.sh`)을 zshenv와
  같이 맨 앞에 둔다. tmux의 `run-shell`·popup 명령(prefix + @ 등)은 서버
  환경으로 실행되기 때문이다. `XDG_DATA_HOME`을 바꿔 쓰면 unit의 경로도 같이
  바꿔야 한다.
- **`default-command`는 단순 명령 하나다.** pane 내용을 저장하므로 resurrect는
  pane을 `cat <저장 내용>; exec <default-command>`로 다시 연다. `if ...; fi`
  같은 복합 명령은 `exec if ...`가 되어 복구된 pane이 모두 바로 종료된다.
  그래서 설정을 불러올 때 zsh가 있으면 `zsh -il`, 없으면 비워 두어 tmux가
  기본 shell을 login shell로 띄운다. zsh를 나중에 설치했다면 설정을 다시
  불러온다(prefix + r).
- **제목이 빈 pane:** tmux-resurrect의 save.sh는 pane 정보를 탭으로 나눠
  `read`로 읽는데, bash는 IFS가 공백 문자(탭 포함)이면 빈 칸을 옆 칸과 합친다.
  그래서 제목이 빈 pane은 뒤의 칸이 모두 한 칸씩 밀린 채 저장되고, 복구하면 홈
  디렉터리에서 열리며 명령도 잃는다. 저장 hook은 이런 줄을 실행 중인 pane의
  정보로 다시 쓰고, 제목이 비어 있으면 디렉터리 이름을 제목으로 쓴다. 명령이
  여러 줄로 저장되어 생긴, 어느 종류에도 속하지 않는 줄은 지운다.
- tmux 3.4(Ubuntu 24.04)는 `show-option -v` 출력에서 `$`를 `\$`로 바꾸므로,
  plugin 옵션 값에는 `$`를 넣지 않고 설정을 불러올 때 절대경로로 계산한다.

## 사용자 입장에서의 동작

1. 평소에는 별도 조작 없이 1분마다 현재 작업환경이 저장된다.
2. PC를 재부팅한 뒤 Ubuntu에 로그인한다.
3. tmux가 백그라운드에서 시작되어 마지막 저장본을 자동 복구한다. 로그인용
   임시 세션(`__continuum_startup`)은 다른 세션이 복구된 경우에만 정리된다.
   저장본 자체에 `__continuum_startup` 세션의 창이 있으면(처음 로그인 때 그
   세션에서 작업한 경우) 그 창들은 그대로 복구되고 지워지지 않는다. 이 정리는
   서버 시작 직후의 자동 복구에만 적용되고, 나중에 누른 prefix + C-r은
   `__continuum_startup`을 건드리지 않는다.
4. 복구 명령이나 버튼을 누를 필요는 없다. 화면을 볼 때만 터미널에서 tmux에
   접속한다. 터미널 창을 강제로 열지는 않는다.

이미 tmux 서버에 세션이 있으면 자동 시작을 건너뛰어 기존 작업을 유지한다.
로그아웃이나 그래픽 세션 재시작만으로는 서비스가 멈추지 않는다
(`graphical-session.target`에 묶여 있지 않다). 다만 계정에 linger가 꺼져 있으면
마지막 세션이 끝날 때 systemd 사용자 관리자 자체가 종료된다. 이때 서비스는
먼저 저장한 뒤 tmux를 종료하고, 다음 로그인에서 복구한다.

### 복구 전 저장 보류

새로 시작한 tmux 서버는 복구 전까지 로그인용 임시 세션만 가지고 있다. 이때
저장하면 `last`가 거의 빈 저장본을 가리키게 되므로, `resurrect-save`는 이
서버가 마지막 저장본을 복구하기 전에는 저장하지 않고 이전 저장본을 그대로
둔다(종료 코드 75, 1분 타이머에서는 정상 종료로 처리). 자동 복구를 건너뛴
경우(`~/tmux_no_auto_restore`, 다른 tmux 서버 실행 중, 복구 실패)에도 같다.
`tmux.service` 종료 때의 저장도 같은 규칙을 따른다.

- 복구가 끝나면(자동 복구 또는 prefix + C-r) 서버에
  `@tmux-restore-complete on`이 설정되고 그때부터 저장이 다시 진행된다.
- 복구하지 않고 지금 상태를 새 기준으로 저장하려면 다음을 실행한 뒤
  저장한다.

```sh
# 이전 저장본 대신 현재 tmux 상태를 저장 기준으로 삼는다
tmux set-option -g @tmux-restore-complete on
```

- 이 규칙이 생기기 전부터 떠 있던 서버는 시작 후 스스로 저장한 기록
  (`@continuum-save-last-timestamp`)이 있으므로 계속 저장된다.
- 저장이 보류되면 `journalctl --user -u tmux-resurrect-autosave.service`에
  이유가 남는다.

### 종료 중 저장 보류

PC를 끄거나 재부팅하면 systemd 사용자 관리자가 `tmux.service`와 함께 사용자
세션의 다른 unit도 멈춘다. pane은 별도 systemd scope(위 "pane별 systemd
scope")에서 실행되므로 그 scope들도 함께 멈춘다. 그러면 Codex·Claude는 SIGTERM을 받고
먼저 끝나고, 그 뒤에 실행되는 종료 저장은 AI 세션이 하나도 없는 상태를 본다. 그
저장본이 `last`가 되면 다음 로그인에서 창만 복구되고 세션은 다시 열리지 않는다.
그래서 `resurrect-save`는 다음 경우에 `last`를 바꾸지 않는다.

- pane scope가 정지 중(`deactivating`)이면 저장하지 않는다. shell은 SIGTERM을
  무시하므로 scope는 tmux가 pane을 닫을 때까지 정지 중으로 남고, 같은 순간에
  시작한 종료 저장이 이를 본다.
- 사용자 관리자가 종료 중이거나, 종료 저장인데 systemd에 물어볼 수 없으면
  저장은 하되, 이전 `last`에 있던 Codex·Claude 대화가 새 저장본에 없으면 새
  저장본을 버린다. 비교는 저장 hook이 하며, upstream이 `last`를 바꾸기 전이다.
- 저장 도중에 종료가 시작된 경우도 같다. hook은 대화가 빠졌을 때 systemd
  상태를 한 번 더 확인한다.

이때 `last`는 세션이 살아 있던 마지막 저장본(최대 1분 전)으로 남는다.
종료 저장인지는 systemd가 `ExecStop=`·`ExecStopPost=` 명령에만 넘기는
`SERVICE_RESULT`로 구분하고, 건너뛴 종료 저장은 성공(0)으로 끝난다. 타이머
저장은 75로 끝난다.

평소 저장에서 빠진 대화는 사용자가 끝낸 것으로 보고 그대로 저장한다.
`systemctl --user stop tmux.service`만 한 경우에는 pane scope가 멈추지 않으므로
그때의 상태가 그대로 저장된다.

## 복구 범위와 제한

- 저장하는 것은 **작업환경과 재개 정보**다. 실행 중 프로세스의 메모리 상태나
  완료되지 않은 계산을 그대로 보존하지 않는다.
- 일반 명령이나 SSH 연결은 자동으로 다시 실행하지 않는다. 다시 실행하는 것은
  resurrect 기본 목록(vi, less 등)과 hook이 확인한 `codex resume <ID>`,
  `<claude 경로> --resume <ID>`뿐이다. Claude 경로는 저장 시점 PATH에서 찾고,
  없으면 `~/.local/bin/claude`를 쓴다. 공백이 든 경로는 다시 실행하지 않는다.
- resurrect는 저장된 명령을 pane의 shell에 입력해 다시 실행한다. 그래서 hook은
  AI가 아닌 pane의 명령을 실행 중인 프로세스의 인자에서 shell 인용으로 다시
  만든다. `a;cmd` 같은 파일 이름은 인자 하나로 전달되고 명령으로 실행되지
  않는다. 저장된 문자열과 실제 인자가 정확히 맞지 않거나 제어 문자가 있으면
  그 명령은 비운다(빈 shell로 복구).
- Codex는 실행 중인 프로세스가 연 thread lock·rollout에서 확인한 대화를
  우선한다. TUI 안에서 /new, /resume으로 대화를 바꾸면 명령줄의
  `codex resume <ID>`는 예전 ID로 남기 때문이다. 명령줄 ID는 실행 중 증거가
  없거나 같은 ID일 때만 쓰고, 서로 다르면 확인된 대화를 쓰며 확인할 수 없으면
  빈 shell로 복구한다.
- 여러 TUI가 공유 app-server에 붙는 Codex 버전(0.178에서 확인)에서는 lock을
  TUI 프로세스가 아니라 app-server가 잡는다. 그러면 확인할 수 있는 것은
  명령줄의 `codex resume <ID>`뿐이다. `codex`로 새로 시작한 대화는 빈 shell로
  복구되고, TUI 안에서 /new, /resume으로 바꾼 대화는 명령줄의 예전 ID로
  저장된다.
- 인터넷 연결 없이 로그인하면 복구된 Codex가 곧 스스로 끝날 수 있다(원인은
  확인하지 못했다). 끝난 pane은 다음 저장에서 빈 shell로 기록되지만,
  `resurrect-ai-recover`는 로그인 때 복구한 저장본을 근거로 쓰므로 연결된 뒤
  `--apply`로 다시 띄울 수 있다(아래 사용법).
- PC를 끄면 마지막 자동 저장(최대 1분 전)의 상태로 복구된다. 예기치 않은 종료
  에서도 마지막 저장 이후 약 1분의 변경은 누락될 수 있다. 저장 실패나 디스크
  문제까지 포함한 절대적인 1분 보장은 아니다.
- 이전 기록에 없는 세션·대화는 복원할 수 없다.
- OS 로그인 자체를 자동화하지 않는다. 기준은 데스크톱 로그인이다.
- 저장본에는 터미널 출력 기록이 들어 있으므로 이 PC에만 둔다. 디렉터리는
  0700, 파일은 0600으로 만들며 저장소나 외부로 올리지 않는다.
- 수동 복구(prefix + C-r)는 upstream 동작상 이미 있는 창의 이름·배치·포커스를
  저장본대로 바꿀 수 있다. 이미 열린 pane의 프로세스는 덮어쓰지 않는다.

## 사용법

- 수동 저장: prefix(`C-a`) 다음 `C-s`. 수동 복구: prefix 다음 `C-r`.
- 저장본 위치: `${XDG_DATA_HOME:-$HOME/.local/share}/tmux/resurrect/last`
  (가장 최근 저장본을 가리키는 링크).
- 상태 확인:

```sh
systemctl --user status tmux.service tmux-resurrect-autosave.timer
```

- 로그인 뒤 확인. 이 tmux 서버가 시작할 때 복구한 저장본의 Codex·Claude
  대화가 모두 실행 중이면 `RESULT: PASS`(종료 코드 0)다. 그 저장본이 종료 중에
  찍힌 것이면(직전 저장본의 대화가 대부분 빠졌으면) FAIL로 알리고 근거로 쓸
  저장본 이름을 보여 준다.

```sh
~/.dotfiles/tmux/resurrect-ai-recover
```

- 실행 중이 아닌 대화를 원래 pane에서 다시 띄우기. 같은 위치에서 기록된
  디렉터리(또는 그 대화가 시작된 디렉터리)에 있고, 프로그램이 돌지 않는 빈
  프롬프트의 shell에만 하나씩 입력한다. 남은 메모리가 3GB
  (`--min-available-gb`)보다 적으면 멈춘다.

```sh
~/.dotfiles/tmux/resurrect-ai-recover --apply
```

- 다른 저장본을 근거로 쓰기(예: 위 확인이 알려 준 저장본). `--apply` 없이
  실행하면 표만 출력한다.

```sh
~/.dotfiles/tmux/resurrect-ai-recover --snapshot tmux_resurrect_YYYYMMDDTHHMMSS.txt
```

- pane이 자기 scope에서 실행 중인지 확인(`managed`가 true면 이 서버의 pane을
  옮긴다):

```sh
~/.dotfiles/bin/tmux-pane-scope status
```

- 자동 저장이 입력을 느리게 하는지 측정(저장 10회, 약 11분). tmux 서버에
  25ms마다 `display-message`를 보내 왕복 시간을 재고, 사용자 journal의 자동 저장
  시작·끝으로 저장 중과 그 밖을 나눈다. 저장 중 p99가 50ms 이하이고 최대가
  200ms 이하이거나, 둘 다 저장 밖의 1.5배 이내이면 PASS다.

```sh
~/.dotfiles/bin/tmux-save-latency
```

- 1분 자동 저장 끄기:

```sh
systemctl --user disable --now tmux-resurrect-autosave.timer
```

- 로그인 시 자동 시작 끄기(continuum이 다시 켜지 않는다):

```sh
systemctl --user disable tmux.service
```

- tmux를 시작할 때의 자동 복구만 끄기(upstream continuum 기능). 이때도
  복구 전에는 자동 저장이 보류된다("복구 전 저장 보류" 참고):

```sh
touch ~/tmux_no_auto_restore
```

- 로그인 후 복구된 pane에 그래픽 환경 변수가 있는지 확인(tmux 안에서):

```sh
tmux show-environment -g WAYLAND_DISPLAY DISPLAY
```

설치기로 켠 unit을 직접 끄면 설치기 상태 확인에서 변경된 항목으로 보일 수
있다.

## 확인한 내용

이 저장소의 시험이 확인하는 내용만 적는다.

- `tests/unit/test_resurrect_ai_session.py`
  - Codex·Claude 명령 인자 해석이 명시적이고 모호하면 실패하는지, Claude
    옵션을 좁게 보존하는지.
  - Claude 실행 경로를 저장 시점 PATH에서 찾고, 없거나 상대경로이면
    `~/.local/bin/claude`로 대체하는지.
  - 여러 AI ID가 보이면 복구하지 않고, Codex는 metadata로 확인된 root 대화
    하나만 고르는지. Codex 명령줄 ID보다 실행 중 thread lock이 우선하고,
    둘이 어긋나면 추측하지 않는지.
  - 일반 명령은 실행 중 인자와 정확히 맞을 때만 shell 인용으로 다시 만들고
    (`a;cmd` 같은 인자가 명령이 되지 않는지), 맞지 않으면 비우는지. 확인되지
    않은 AI 명령은 비우는지. 저장본 쓰기가 원자적이며 0600이고, 성공 표시가
    성공한 경우에만 남는지.
  - 제목이 빈 pane 때문에 칸이 밀린 줄을 실행 중인 pane 정보로 다시 쓰는지
    (디렉터리, 명령, AI resume 명령), 제목에 든 탭도 고치는지, 어느 종류에도
    속하지 않는 줄은 지우는지.
  - 종료 중에 AI 대화가 빠진 저장본은 이전 저장본과 바이트 단위로 같게
    되돌리고 표시에 그 사실을 남기는지, 종료 중이 아니면 그대로 저장하는지,
    대화가 그대로면 systemd에 묻지 않는지.
  - 이 기능의 파일(tmux.conf 포함)에 특정 사용자 홈의 절대경로, 고정된 DISPLAY
    값, 특정 PC의 개인 설정 설명이 없는지. unit이 `graphical-session.target`
    뒤에 시작하고 로그아웃에 묶이지 않는지, 두 unit의 PATH에 설치기 도구
    디렉터리가 있는지, 종료 순서와 1분 타이머, 저장 보류(75)가 unit 실패가
    아닌지, tmux.conf와 resurrect.conf가 선언한 plugin이 모두 commit으로
    고정됐는지.
- `tests/unit/test_resurrect_ai_recover.py`
  - 저장 hook이 쓰는 형태의 resume 명령만 받아들이는지(명령 덧붙이기, 다른
    옵션, 상대경로 실행 파일 거부), 끝나지 않은 저장본을 알아보는지, 서버가
    시작할 때 복구한 저장본과 종료 중에 찍힌 저장본을 찾는지, pane마다 가장
    최근 기록만 쓰는지.
  - 입력하면 안 되는 pane 상태를 모두 거부하는지, 공유 Codex app-server가 잡은
    대화를 실행 중으로 세지 않는지.
- `tests/unit/test_tmux_save_latency.py`
  - 백분위 계산, 판정(절대 기준, 저장 밖과 비교한 상대 기준), journal의 자동
    저장 시작·끝을 짝지어 표본을 나누는지(측정 전에 시작했거나 아직 안 끝난
    저장은 어느 쪽에도 넣지 않음).
- `tests/unit/test_tmux_pane_scope.py` (가짜 tmux·systemd·cgroup)
  - scope 이름이 `resurrect-save`가 종료 때 보는 `tmux-pane-*.scope`와 맞는지
    (같은 이름이 있어 새 이름으로 다시 만들 때도), `tmux.service`가 띄운 서버만
    다루는지(socket·cgroup·`INVOCATION_ID` 중 하나라도 다르거나 systemd가 없으면
    손대지 않음).
  - 서버 cgroup에 남은 프로세스만 옮기는지, 복구가 끝날 때까지 기다리고
    `--during-restore`만 예외인지, pane을 떠난 프로세스는 프로세스 트리마다
    scope 하나인지, `busctl`이 없어도 traceback 없이 실패하는지.
- `tests/integration/test_tmux_resurrect_integration.py` (고정 commit의 upstream
  TPM·plugin을 임시 디렉터리에 받아 별도 socket의 tmux로 실행.
  `TMUX_TEST_BINARY`로 22.04의 tmux 3.2a 같은 다른 tmux를 고를 수 있다)
  - 로그인 재현: 전체 tmux.conf와 TPM을 `tmux.service`와 같은 방식(unit의
    PATH, `new-session -d -s __continuum_startup`)으로 시작하고 저장 → 서버
    종료 → 새 서버 시작 → continuum 자동 복구 후 세션·창 이름·경로와 pane
    내용(저장 전에 출력한 표시 문자열)이 돌아오는지, 로그인 세션에 저장된
    창도 남는지.
  - `~/tmux_no_auto_restore`로 자동 복구를 건너뛴 서버에서 타이머·종료 저장이
    `last`를 바꾸지 않고, 그 뒤 prefix + C-r로 전체 작업환경이 복구되는지.
    복구 전 저장 보류, 명시적 해제, 규칙 이전부터 떠 있던 서버의 저장 유지.
  - unit PATH로 시작한 서버의 `run-shell`에서 도구 디렉터리의 `fd`가 보이는지,
    작은따옴표가 든 디렉터리에서 prefix + @ 명령이 디렉터리 이름을 실행하지
    않는지(tmux 3.3 이상).
  - `tail -f 'a;touch PWNED;#'`를 저장·복구해도 명령이 인자로만 다시 실행되는지.
  - `default-command`가 resurrect의 `exec` 접두어와 함께 문법 오류가 없는지.
  - 설정이 저장 디렉터리·hook 경로를 절대경로로 풀고, plugin을 불러온 뒤에도
    C-s가 wrapper를 가리키는지.
  - continuum 부팅 처리가 unit 파일을 쓰지 않고 enable도 하지 않으며, 사용자가
    끈 unit을 다시 켜지 않는지(가짜 `systemctl`로 호출 기록).
  - 접속한 화면 없이 저장 → 서버 종료 → 복구 후 세션·창 이름·경로·pane
    좌표와 크기가 같은지, 저장 디렉터리 0700과 저장본 0600인지, 확인된 Codex·
    Claude 대화만 다시 실행되고 ID를 모르는 Claude pane은 빈 shell로 남는지,
    다시 복구해도 기존 pane 프로세스가 유지되는지.
  - 저장 hook이 실패하면 이전 저장본이 유지되는지.
  - 제목을 비운 pane을 저장·복구해도 저장본의 줄이 온전하고 그 pane이 원래
    디렉터리로 돌아오는지.
  - 종료 재현: pane의 가짜 Codex·Claude를 먼저 끝낸 뒤 `tmux.service`의 종료
    저장을 systemd와 같은 방식(`SERVICE_RESULT`)으로 실행해도 `last`와 그 안의
    resume 명령이 그대로이고, 새 서버에서 복구하면 각 pane에서 그 명령이 실행
    중인지. pane scope 정지 중, 사용자 관리자 종료 중, systemd 응답 없음의 세
    경우(가짜 `systemctl`).
  - 타이머 저장도 같은 상황에서, 그리고 저장 도중에 종료가 시작된 경우에
    `last`를 바꾸지 않는지.
  - 사용자가 끝낸 대화는 다음 저장과 평소의 종료 저장에서 빠지는지.
  - `resurrect-ai-recover`: 저장본을 근거로 표만 출력할 때는 아무것도 입력하지
    않고, `--apply`는 없는 대화를 원래 pane에서 다시 띄우며, 이미 실행 중인
    대화는 다시 띄우지 않는지. 프롬프트에 입력 중인 글자가 있거나, 프로그램이
    돌고 있거나, 디렉터리가 다르거나, 대화 기록이 없거나, pane이 없거나,
    메모리가 모자라면 입력하지 않는지. 로그인 뒤 확인이 종료 중에 찍힌 저장본을
    복구한 경우를 FAIL로 알리는지, 로그인 뒤 끝난 대화를 `--apply`로 다시
    띄우는지, 종료 재현 뒤의 로그인에서 PASS인지.
  - pane scope 연결: `tmux.service`가 띄운 것처럼 꾸민 서버(기본 socket,
    `INVOCATION_ID`, 가짜 `systemctl show`)에서 새 창·pane·세션이 만들어진 직후
    scope 요청이 가는지(가짜 `busctl`), 복구 때는 pane을 옮기는 요청이 그 안의
    가짜 Codex·Claude가 시작하기 전에 가고 배치가 그대로인지, 그렇지 않은
    서버에서는 요청이 없는지.
  - 로그인용 임시 세션이 복구 전에는 남고, 복구 후에만 정리되는지. 나중의
    수동 복구는 그 세션을 지우지 않는지.

실제 PC 재부팅, 데스크톱 로그인 시 서비스 시작 순서와 그래픽 환경 변수,
systemd 타이머의 실제 동작, 실제 종료 순서에서 systemd가 보고하는 상태는 이
시험들이 확인하지 않는다. 각 PC에서 위 상태 확인 명령으로 확인한다.
