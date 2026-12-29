# 실거래 코드가 백테스트와 일치하는지 — 조사 결과와 남은 확인

**조사 2026-11-10 · 조사자: 클라우드 세션(Vultr 접근 불가) · 미완 항목 있음**

이 문서는 **Vultr 박스에서 이어받아 끝내야 하는 확인** 하나를 남겨둔 상태입니다.
§4를 그 박스에서 실행하고 §5에 결과를 적으면 끝납니다.

---

## 0. 왜 이 문서가 따로 있는가

클라우드 세션은 Vultr 박스에 닿을 수 없습니다. 그래서 **깃허브에 있는 코드**는
검증했지만 **그 박스에 실제로 배포돼 주문을 내고 있는 코드**가 그것과 같은지는
확인하지 못했습니다. 그 한 가지만 남았습니다.

---

## 1. 리포지토리에 계보가 둘 있습니다

```
a13728f (2026-09-12 12:39)
   ├── codex 26커밋 (09-12 23:34 ~ 10-24)   ← VPS 실거래 계보
   │      tip: 9a4fb8f  테스트 1,529건
   │      10-12 실거래 전환
   └── 내 4커밋 (09-12 22:30 ~ 11-09)        ← 백테스트 계보
          tip: d43315b  표본 2026-11-09까지
```

⚠️ **기본 브랜치가 백테스트 계보(`claude/nice-albattani-s4qjto`)입니다.**
운용 하드닝 26커밋이 기본 브랜치에 없습니다. 기본 브랜치에서 배포하면
실거래 운용 코드가 전부 빠집니다.

---

## 2. 일치하는 것 — 검증 완료

| 항목 | 결과 |
|---|---|
| `src/live_core.py` (공유 결정 코어) | **diff 0 — 바이트 동일** |
| `src/trade_core.py` | **diff 0** |
| `bb_squeeze_{combined_v6e_dynamic,v5,long_v1}.py` | 동일 |
| 전략 파라미터 | 동일 (위험 2% · 총 4% · 5배 · 6개 · 숏 절반 · BCH 제외) |
| codex 백테스트 재현 | 427건 / 812506.3415389362 **정확히 일치** |
| codex 자체 테스트 | 1,529건 통과 |
| 400봉 Stage-1 게이트 | PASS, 잔차 4.752e-14 (양쪽 동일) |
| 전략 로직 구현 파일 | `live_core.py` 하나 — 중복 구현 없음 |

`trader.py` 독스트링의 *"If you find strategy logic in this file, it is a bug"*가
그대로 남아 있습니다. 공유 코어 구조는 지켜졌습니다.

---

## 3. 불일치 — 전 구간 게이트가 깨져 있습니다 ★

**기본값 400봉은 통과하지만 전 구간은 실패합니다.**

| 커밋 | 일치 | 선택 | 사이징 잔차 |
|---|---|---|---|
| `a13728f` (분기점) | **393/393** | PASS | 1.562e-10 |
| `13cefb23` (10-20) | 393/393 | PASS | 1.562e-10 |
| **`b1e55e74` (10-20 21:54)** | **380/393** | **FAIL** | **6.458e-01** |
| 이후 7개 커밋 전부 | 380/393 | FAIL | 6.458e-01 |
| `9a4fb8f` (tip) | 380/393 | FAIL | 6.458e-01 |

**원인 커밋: `b1e55e74` "Preserve dispatch evidence and independent position recovery"**

### 반증 시도 — 전부 실패

게이트 자신이 *"잔차가 ReplayBroker의 현금 원장 탓일 수 있다"*고 경고하므로 확인했습니다.

- 하네스(`replay.py`) 변경은 `AccountState`에 **필드 2개 추가뿐**이고 `equity()`를
  건드리지 않습니다 (`partial_taken`, `execution_changes_verified=True`)
- **같은 하네스로 `a13728f`는 통과**합니다 — 표본도 동일(백테스트 393건)
- `ReplayBroker`는 `execution_changes_verified=True`라 새 검증 경로가 막는 것도 아닙니다

### 기전

실거래 경로를 계측한 결과 **HALT 0회, 오류 0건**입니다. 유일한 스킵 사유는
**`cap` 303회**입니다.

즉 충돌이 아니라 **자산(equity) 계산이 어긋나 위험한도가 다른 지점에서 걸리는**
것이고, 종목 불일치는 그 하류입니다. 불일치 패턴이 이를 뒷받침합니다 —
같은 봉에서 다른 종목(`1641441600000`: 백테스트 XRP vs 실거래 DOGE), 또는
같은 종목이 한 봉 차이(`1683403200000` vs `1683417600000`).

전략 파라미터는 멀쩡하므로 **자산 조회·귀속 경로**를 봐야 합니다.
`b1e55e74`는 `strategy_broker.py`(+408), `trader.py`(+250)를 바꿨습니다.

### 과정 문제

`b1e55e74`는 **테스트 파일 15개를 추가했는데 Stage-1 게이트 테스트는 없습니다.**
게이트를 깬 커밋이 게이트를 돌리지 않았습니다. 기본값 400봉으로는 지금도
통과하므로 드러나지 않습니다.

---

## 4. Vultr에서 해야 할 확인 ← 남은 작업

클라우드 세션은 그 박스에 닿을 수 없어서 **실제로 배포된 코드를 못 봤습니다.**
§2·§3은 전부 "깃허브에 있는 codex tip" 기준입니다.

### 4.1 올바른 파이썬 찾기

봇이 돌고 있으니 numpy가 있는 파이썬이 있습니다. 보통 venv이고, 서비스 정의가
가장 확실합니다.

```bash
systemctl list-units --all | grep -iE 'bb|squeeze|lighter|live'
systemctl cat <유닛이름>      # ExecStart = 파이썬, WorkingDirectory = 배포 경로
```

레포 안 venv를 쓰는 경우:

```bash
ls -d */bin/python* .venv/bin/python* 2>/dev/null
```

### 4.2 배포된 커밋과 게이트

```bash
cd <WorkingDirectory>
git log --oneline -1          # 배포된 커밋 — 이게 가장 중요
git status --short            # 커밋되지 않은 로컬 수정이 있는지
<파이썬> src/live/replay.py --bars 99999 2>&1 | tail -15
```

### 4.3 결과 해석

| 출력 | 의미 | 조치 |
|---|---|---|
| `393 matched` / `PASS` | 배포된 코드는 `b1e55e74` **이전** | 그 커밋 이후를 올리지 말 것 |
| `380 matched` / `FAIL` | §3 회귀가 **실거래에 들어가 있음** | 증액 전 반드시 수정 |
| 그 외 숫자 | 깃허브에 없는 코드가 돌고 있음 | `git log`·`git status`로 추적 |

`git log`가 `9a4fb8f`가 아니면 §2·§3 결론을 그 커밋 기준으로 다시 봐야 합니다.

---

## 5. 확인 결과 — 여기에 적어주세요

```
배포 커밋:
로컬 수정:
게이트 출력:
판정:
```

---

## 6. 그 외 실거래 쪽에 없는 것

1. **END가 아직 2026-09-01입니다.** 2026-11-09까지 연장한 백테스트(수수료 0 기준
   CAGR 39.59%, 새 구간 69.8일 -13.21%)가 거기 없습니다. 그 박스에서 백테스트를
   돌리면 옛 44.75%가 나옵니다.
2. **실측 슬리피지 연구가 없습니다.** `slippage_of` 훅, `cost_study.py`, 용량 곡선,
   유니버스 사다리가 전부 백테스트 계보에만 있습니다. 즉 **운용 중인 시스템은
   "자본이 커지면 수익구조가 망가진다"는 결론(자산 100k CAGR 31%, 1M -2.5%)을
   모릅니다.** 소액 테스트 중에는 무해하지만 증액 판단에는 필수입니다.
3. **www.binance.com 폴백이 제거됐습니다.** codex의 `BINANCE_HOSTS`는
   `fapi.binance.com` 하나뿐입니다(호스트 주입은 가능). 제가 그 호스트를
   "문서화된 공개 API가 아니다"라고 단 유보를 반영한 변경으로 보이며 합리적입니다.
   단, 451이 나오는 지역으로 옮기면 봉 수집이 실패합니다.

---

## 7. 권고

1. **§4를 먼저 하십시오.** 나머지 판단이 전부 그 결과에 달려 있습니다.
2. **게이트를 CI에 `--bars 99999`로 넣으십시오.** 기본값 400봉은 이 회귀를 못 잡습니다.
3. **기본 브랜치를 정리하십시오.** 지금 기본 브랜치에 운용 코드가 없습니다.
4. **두 계보를 합치십시오.** 전략 코어가 동일하므로 충돌은 `data_io.py`와
   `frontier_engine.py` 두 파일뿐일 것으로 보입니다(미검증 — 실제 머지는 안 해봤습니다).

---

## 8. 재현 명령 (이 조사를 다시 하려면)

```bash
git fetch origin codex/retired-order-audit-20261024
git worktree add --detach /tmp/codex origin/codex/retired-order-audit-20261024
cd /tmp/codex && python3 src/live/replay.py --bars 99999     # FAIL 재현
git worktree add --detach /tmp/base a13728f
cd /tmp/base && python3 src/live/replay.py --bars 99999      # PASS 대조
git diff a13728f origin/codex/retired-order-audit-20261024 -- src/live/replay.py
```

---

## 추가 확인 2026-12-29 — 실거래는 Lighter 시세로 신호를 내는 것으로 보임

- 12-28 XRP 숏: 00:00Z 봉의 BB폭 확대율이 Binance 11.8%, Lighter 12.3%(기준 12%)라 신호가 Lighter에만 있습니다.
- 실거래 2R 익절가에서 역산한 1R(0.013275)이 Lighter ATR(0.013274)과 일치하고 Binance ATR(0.013623)과 다릅니다.
- GitHub의 모든 계보에서 `feed.py`는 Binance 봉을 읽습니다. 따라서 **배포된 코드가 GitHub에 없는 버전일 가능성이 큽니다**(박스 미확인).
- Lighter 시세 백테스트: `python src/live/lighter_run.py --out results_lighter10_20261229`
  (2025-07-01~, 10종목, 수수료 0, 총한도 4%): +33.0% / MDD -29.1%. 같은 구간 Binance +19.4% / -29.8%.
  진입 95건 공통, Lighter에만 9건, Binance에만 7건. `--fetch`는 `data/lighter/`를 다시 받습니다.
- 6종목(ADA·LTC·AVAX·LINK 제외, 실거래 미적용) 같은 조건: Lighter +47.2% / MDD -25.2%, Binance +32.6% / -24.5%.
  산출물 `results_lighter6_20261229`, 명령은 `lighter_run.py --drop ...`.
