# hermes-a2ui-slack (한국어 요약)

에이전트가 보낸 [A2UI v1.0](https://a2ui.org/specification/v1.0-a2ui/) 화면을 지금 대화 중인 Slack
스레드에 Block Kit 카드로 그리는 [Hermes Agent](https://github.com/NousResearch/hermes-agent)
플러그인입니다. 버튼을 누르거나 모달을 제출하면 입력값과 함께 같은 세션의 다음 사용자 메시지로
에이전트에게 돌아갑니다. 검증, 탭 전환, 입력에 따라 바뀌는 텍스트는 에이전트를 거치지 않고 Slack
안에서 바로 처리됩니다. 자세한 내용은 [README.md](README.md)를 보세요.

## 설치

```bash
hermes plugins install kimjisub/hermes-a2ui-slack
hermes plugins enable a2ui-slack
```

버튼 결과가 에이전트에게 돌아가려면 `config.yaml`에 다음 권한이 필요합니다.

```yaml
plugins:
  entries:
    a2ui-slack:
      allow_gateway_injection: true
```

도구: `a2ui_render(messages, progressive?)`, `a2ui_capabilities()`.

## 지원 범위

- 메시지: `createSurface`, `updateComponents`, `updateDataModel`, `deleteSurface`, 그리고 함수 RPC
  (`callRendererFunction`/`rendererFunctionResponse`, `callAgentFunction`/`agentFunctionResponse`)
- 기본 카탈로그의 컴포넌트 18개와 함수 14개 전부(A2UI conformance 함수·표현식 사례 197개 통과).
  Slack 카탈로그에는 `Table`, `notify`, `copyText`, `getDataModel`이 있습니다.
- `@checks`: 누를 때 검증합니다. 실패하면 항목 아래에 오류를 보여 주고 에이전트에는 보내지 않습니다.
  모달에서는 `response_action: errors`로 보여 줍니다.
- Tabs는 실제 탭 바로, Modal은 실제 Slack 모달로 그립니다.
- 다른 컴포넌트가 읽는 입력값은 바뀔 때 카드를 다시 그립니다.
- 오류 보고(`VALIDATION_FAILED` 등)와 capability 조회(`a2ui_capabilities`)를 지원합니다.
  컴포넌트별 `@catalogId`도 섞어 쓸 수 있습니다.
- markdown·table·video 블록, 색 막대 첨부, email/url/rich text 입력, overflow 메뉴, 이미지
  갤러리를 씁니다. Slack이 블록을 거부하면 한 번 보수적으로 다시 그립니다.

Slack이 근본적으로 못 하는 것(버튼 비활성화, 키 입력마다 바인딩, 비밀번호 입력, 자유 배치 등)과
그 이유, 대체 방식은 [README.md의 Slack limits](README.md#slack-limits)에 정리돼 있습니다.

## 라이선스

MIT © 2026 Jisub Kim. `_vendor/`, `catalogs/basic_catalog_v1_0.json`, `tests/conformance/`는
A2UI 프로젝트(Apache-2.0, Google LLC)에서 가져왔습니다.
