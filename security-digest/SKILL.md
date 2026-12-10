---
name: security-digest
description: "指定日（既定は直近24時間・当日）の高深刻度CVE・悪用確認済み脆弱性（KEV）と主要なセキュリティニュースを、NVD・CISA・JPCERT/CC・IPA・JVN・ベンダー公式アドバイザリなどの一次情報から収集して要約する。「今日のCVEが高いものやセキュリティニュースをまとめて」「本日の重要な脆弱性情報は？」といった日次・直近のセキュリティ動向の収集依頼で使う。個別リポジトリのコード脆弱性診断や依存関係アップデート作業には使わない。"
---

# Security Digest

その日の高深刻度CVE（CVSS 7.0以上、特に9.0以上のCriticalや悪用確認済み脆弱性）と主要なセキュリティニュースを、公的機関・ベンダーの公式一次情報に基づいて日本語でまとめる。

## 一次情報の原則

- **根拠URLは公式一次情報のみを引用する**：公的DB・CERT・政府機関（NVD、CVE.org、CISA、JPCERT/CC、IPA、JVN / JVN iPedia、NCSC-UK、NISC等）および開発元・当事者組織の公式セキュリティアドバイザリ・公式発表（GitHub Security Advisories、MSRC、Apple、Google、AWS、各製品PSIRT、被害組織の公式リリース等）を参照する。
- **二次メディア単体を根拠にしない**：セキュリティ系ニュースサイトやSNSは話題の探索手がかりに留め、必ず一次発表ページを開いて影響範囲・修正状況・公表日を確認し、公式URLを貼る。公式発表が存在しない未確認情報は含めない（個別に質問された場合のみ「公式発表未確認」と明記する）。
- **事実の状態を区別する**：
  - 悪用状況：`悪用確認済み（CISA KEV / 公的機関の注意喚起）` / `PoC公開` / `悪用報告なし・未確認` を混同しない。
  - スコアの出典：公開直後のCVEはNVDが未解析（`Awaiting Analysis`）でCNA/ADP付与スコアのみの場合が多い。`NVD` と `CNA/ADP`（または `GHSA` / `JVN iPedia`）の別を明記する。
  - 対策状況：`修正版公開済み` と `緩和策のみ・未修正` を区別する。

## 収集手順

1. **公式フィードの一括収集**
   同梱スクリプトで NVD API 2.0（CVSS v4.0 / v3.1 / v3.0 の NVD・CNA 両スコア対応）、CISA KEV、GitHub Advisory Database、JPCERT/CC（注意喚起・Eyesブログ）、IPA、JVN / JVN iPedia、CISA Advisories、NCSC-UK、MSRC、Chrome / Google Cloud / AWS の公式フィードを並列取得する。

   ```sh
   # 直近24時間（既定・JST表示）
   python3 <skill-dir>/scripts/fetch_digest.py

   # 特定日（JSTの暦日 00:00〜23:59）、または製品・エコシステム絞り込み
   python3 <skill-dir>/scripts/fetch_digest.py --date YYYY-MM-DD
   python3 <skill-dir>/scripts/fetch_digest.py --keyword linux --keyword npm
   ```

   週末・祝日で該当0件のときや直近数日分を求められたときは `--hours 72` などで期間を調整し、対象期間を冒頭に明記する。スクリプトを実行できない環境や一部ソースが取得エラーになった場合は、[references/official-sources.md](references/official-sources.md) の公式URLを直接取得して補う。

2. **重要項目の一次情報確認とニュース補完**
   - **上位CVEの詳細確認**：悪用確認済み（KEV）や注目度の高い Critical CVE で、NVD概要だけでは影響バージョンや修正版が不明な場合は、出力に含まれるベンダー公式アドバイザリURLや GHSA / JVN ページを確認する。
   - **公式フィード外の主要ニュース補完**：Apple セキュリティリリース（公式RSSなし）、主要OSS・クラウド・境界機器の緊急アドバイザリ、国内公的機関（NISC等）や企業の重大インシデント公式発表など、その日の主要トピックを Web 検索で 1〜2 回補完し、必ず一次情報URLを確認してから採用する。参照先一覧と検証基準は [references/official-sources.md](references/official-sources.md) を参照。

## 優先順位と絞り込み

月例パッチ公開日（Microsoft Patch Tuesday 等）のように CVSS 7.0 以上が数十〜数百件ある日は、全件を羅列せず**全体の件数と主なベンダー内訳**を先に示したうえで、次の優先順で重要項目を詳しく取り上げる（ユーザーから特定技術スタックの指定があればそれを最優先する）。

1. **悪用確認済み・緊急注意喚起**：CISA KEV 新規追加、JPCERT/CC・IPA・CISA・NCSC-UK が注意喚起を出した脆弱性。
2. **Critical（CVSS 9.0以上）**：特に認証不要のリモートコード実行・権限昇格・境界機器/主要OS/主要ランタイム/広く使われるOSSパッケージの脆弱性。
3. **注目の High（CVSS 7.0〜8.9）**：開発者・運用者への影響が広いクラウド、ブラウザ、CI/CD、主要OSSエコシステム（npm / PyPI / Go / Rust 等）の脆弱性。

## 出力構成

日本語で簡潔に整理し、すべての項目に確認済みの完全な公式URLを添える。該当がないセクションは「該当なし（0件）」と1行で示す。

1. **サマリー**：対象期間（JST）、高深刻度CVE総数（Critical / High 内訳）・KEV追加数、その日に最優先で把握すべき要点（1〜3行）。
2. **悪用確認済み・緊急注意喚起**：CISA KEV 追加案件や JPCERT/CC・IPA・CISA の緊急アラート（CVE ID、対象製品、悪用状況、推奨対応・期限、公式URL）。
3. **高深刻度CVEピックアップ（Critical / High）**：CVE ID、CVSSスコア（バージョンと採点元）、対象製品・影響バージョン、脆弱性の内容と修正状況、公式URL（NVD / CVE.org とベンダー・GHSA・JVN）。同一ベンダーの大量更新はまとめ行を添える。
4. **その他セキュリティニュース・公式発表**：公的機関の調査レポート・注意喚起、主要ベンダーのセキュリティアップデート、公式発表された重要インシデント・制度動向の要約と公式URL。
5. **取得状況・未確認事項**（該当がある場合のみ）：レート制限等で未取得だった公式ソースや、一次発表待ちの事項を1〜2行で明記する。
