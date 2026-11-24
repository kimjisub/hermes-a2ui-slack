# hermes-a2ui-slack (한국어 요약)

에이전트가 보낸 [A2UI v1.0](https://a2ui.org/specification/v1.0-a2ui/) 화면을 지금 대화 중인
Slack 스레드에 Block Kit 카드로 그리고, 카드의 버튼을 누르면 그 내용(입력값 포함)을 같은 세션의
다음 사용자 메시지로 에이전트에게 돌려주는 [Hermes Agent](https://github.com/NousResearch/hermes-agent)
플러그인입니다. 자세한 내용은 [README.md](README.md)를 보세요.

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

## 지원 범위

- 메시지: `createSurface`, `updateComponents`, `updateDataModel`, `deleteSurface`
- 컴포넌트: 기본 카탈로그 전체(Tabs·Modal은 펼쳐서, Video·Audio는 링크로)
- 바인딩: `@path`, 리스트 템플릿, `formatString` 등

지원하지 않는 것(함수 RPC, `@checks`, `formatDate`, 커스텀 카탈로그, capability 교환, 오류 보고,
`@accessibility`, 스트리밍)과 Slack 자체의 제약은 [README.md](README.md)에 정리돼 있습니다.

## 라이선스

MIT © 2026 Jisub Kim
