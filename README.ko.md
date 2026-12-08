# hermes-a2ui-slack (한국어)

에이전트가 보낸 [A2UI v1.0](https://a2ui.org/specification/v1.0-a2ui/) 화면을 지금 대화 중인 Slack
스레드에 Block Kit으로 그리는 [Hermes Agent](https://github.com/NousResearch/hermes-agent)
플러그인입니다. 버튼을 누르거나 모달을 제출하면 입력값과 함께 같은 세션의 다음 사용자 메시지로
에이전트에게 돌아갑니다. 그리기와 클릭 처리는 라이브러리
[a2ui-blockkit](https://github.com/kimjisub/a2ui-blockkit)이 하고, 이 저장소는 Hermes에 잇는
부분만 담습니다. 자세한 내용은 [README.md](README.md)를 보세요.

## 설치

```bash
hermes plugins install kimjisub/hermes-a2ui-slack
# a2ui-blockkit은 PyPI에 없어서 Hermes 패키지 관리자가 설치하지 않습니다.
# pyproject.toml에 고정된 커밋을 Hermes의 Python 환경에 직접 설치합니다.
uv pip install --python <hermes venv python> \
  "a2ui-blockkit @ git+https://github.com/kimjisub/a2ui-blockkit@<pyproject.toml의 커밋>"
hermes plugins enable a2ui-slack
```

버튼 결과가 에이전트에게 돌아가려면 `config.yaml`에 다음 권한이 필요합니다.

```yaml
plugins:
  entries:
    a2ui-slack:
      allow_gateway_injection: true
      settings:
        agent_guidance: true   # 기본값
```

도구: `a2ui_render(messages, progressive?)`, `a2ui_capabilities()`.

## 에이전트가 실제로 쓰게 하는 장치

- **시스템 프롬프트 안내**: `agent_guidance`가 켜져 있으면(기본) 새 Slack 세션의 시스템 프롬프트에
  `a2ui-slack.cards` 섹션을 넣습니다(`ctx.register_system_prompt_section`). 세션마다 한 번 만들어
  고정하므로 프롬프트 캐시를 깨지 않습니다. 선택·승인, 여러 값 입력, 비교·표·차트, 진행 상황,
  알림이면 카드를 쓰고, 사실·설명·대화에는 글로 답하라는 내용과 카드 모양 요약이 들어 있습니다.
  끄려면 `settings.agent_guidance: false`(새 세션부터 적용).
- **도구 검색**: Hermes의 도구 검색이 켜져 있으면 플러그인 도구는 모두 `tool_search` 뒤로
  숨겨지고, 플러그인별로 늘 보이게 하는 설정은 없습니다. 그래서 안내 섹션 끝에 `tool_call`로
  `a2ui_render`를 부르는 법을 적었고, 도구 설명 첫 문장을 검색 목록에 맞게 짧게 썼습니다. 모든
  도구를 늘 보이게 하려면 `tools.tool_search.enabled: off`(전체 도구에 적용)입니다.

## 지원 범위

- A2UI 메시지 전부와 함수 RPC, 기본 카탈로그 18개 컴포넌트와 14개 함수.
- Slack 카탈로그로 Block Kit 블록과 요소 전부: 카드, 캐러셀, 나란히 놓이는 레이아웃(Row의
  `weight`가 열 너비), 컨테이너, 행 버튼이 있는 데이터 테이블, 차트, 스트리밍되는 플랜·태스크
  카드, 리치 텍스트, 피드백 버튼, 모든 선택 메뉴, 모달 안의 파일 입력, 워크플로 버튼, 계정 연결.
- Slack이 한 화면에서만 지원하는 블록은 다른 화면에서 기본 블록으로 바꿔 그리고, Slack이 거부하면
  기본 블록만으로 한 번 다시 그립니다.
- 새 블록과 스트리밍은 golden JSON과 가짜 클라이언트로만 검증했고, 실제 Slack API에서의 수락은
  아직 확인하지 않았습니다.

## 라이선스

MIT © 2026 Jisub Kim.
