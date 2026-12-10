---
name: security-digest
description: "指定日（既定は直近24時間・当日）の高深刻度CVE・悪用確認済み脆弱性（KEV）とセキュリティニュースから、SaaS企業のソフトウェアエンジニアに関係する情報をNVD・GHSA・CISA・JPCERT/CC・クラウド公式等の一次情報で収集・要約する。「今日のCVEやセキュリティニュースをまとめて」「本日の重要な脆弱性は？」といった依頼で使う。個別リポジトリのコード診断や依存更新作業には使わない。"
---

# Security Digest

SaaS企業のソフトウェアエンジニア向けに、その日の高深刻度CVE（CVSS 7.0以上、特に Critical や悪用確認済み脆弱性）と主要なセキュリティニュースを、公式一次情報に基づいて日本語でまとめる。

## 対象スコープ（SaaSエンジニア向け）

- **含める対象**：OSSパッケージ・言語ランタイム・Webフレームワーク（npm / Node.js / TS、PyPI / Python、Go、Rust、Ruby / Rails、Java、PHP、.NET 等）、クラウド（AWS / GCP / Cloudflare / Azure / Vercel 等）、コンテナ・OS・インフラ（Linux Kernel、Docker、Kubernetes、Terraform、Nginx / Envoy / Apache、OpenSSL / OpenSSH / Git / curl 等）、DB・ミドルウェア（PostgreSQL / MySQL / Redis / Kafka 等）、CI/CD・開発ツール・AI開発基盤（GitHub / Actions、GitLab、認証・OAuth/OIDC/JWT、エディタ・MCP・エージェント基盤）、ブラウザ・macOSの重大脆弱性、開発者向けサプライチェーン攻撃・認証情報漏えい事案。
- **除外する対象**（明示指定がない限り載せない）：WordPressプラグイン・テーマ、工場・産業用制御機器（ICS / PLC / SCADA）、家庭用ルーター・IoT・プリンタ・家電、個人向けPC/タブレットのBIOS・ドライバ、SaaS開発・運用と無関係なデスクトップソフト（Acrobat等）やローカルCMS。

## 一次情報の原則

- **引用URLは公式一次情報のみ**：NVD、CVE.org、GitHub Advisory Database（GHSA）、OSV、CISA、JPCERT/CC、IPA、JVN、クラウド・開発元公式アドバイザリ（AWS / GCP / Apple / Chrome / MSRC 等）、または当事者組織の公式発表だけを根拠URLとして貼る。二次メディアやSNSは話題の発見に留め、必ず一次発表ページまで遡って確認する。公式発表がない噂は載せない。
- **状態の区別**：悪用状況（`悪用確認済み` / `PoC公開` / `悪用未確認`）、CVSS採点元（`NVD` / `CNA/ADP`・`GHSA`）、対策状況（`修正版あり` / `緩和策のみ・未修正`）を区別する。

## 調べ方

1. 同梱スクリプトで公式フィード（NVD API 2.0、GHSA、CISA KEV / Advisories、AWS / Google Cloud / Chrome Security、JPCERT/CC、IPA、JVN）から SaaS 関連項目を一括抽出する。

   ```sh
   python3 <skill-dir>/scripts/fetch_digest.py                        # 直近24時間（SaaS関連のみ・JST表示）
   python3 <skill-dir>/scripts/fetch_digest.py --date YYYY-MM-DD      # 指定日（JST 00:00〜23:59）
   python3 <skill-dir>/scripts/fetch_digest.py --keyword npm          # 技術領域の追加絞り込み
   ```

   週末等で0件のときは `--hours 72` 等で調整し、対象期間を明記する（全領域が必要な例外時のみ `--all`）。
2. 上位の悪用確認済み（KEV）や Critical CVE で影響バージョン・修正版が不足していれば、出力内の GHSA・ベンダー公式アドバイザリ・CVE.org を確認して補う。
3. 公式RSSがない重要発表（npm / PyPI / GitHub Actions 等のサプライチェーン攻撃、Cloudflare / Vercel / Apple `https://support.apple.com/en-us/100100` 等の緊急セキュリティ発表、開発系SaaSの重大インシデント公式発表）は必要に応じて Web 検索で1〜2回補完し、一次情報URLを確認できたものだけ採用する。

## 返し方

**①悪用確認済み（KEV）・緊急注意喚起 → ②影響の広い Critical（認証不要RCE、主要クラウド・コンテナ・ランタイム・主要OSS） → ③注目の High** の順に、エンジニアが「自社の本番環境・依存パッケージ・開発端末に影響するか」を即判断できる粒度で簡潔にまとめる。該当がない節は「該当なし」と1行で書く。

各脆弱性（2・3節）には、それを理解するための **`前提知識`（1〜2文）** を必ず添える。「RCEとは〜」のような一般用語の辞書的定義や概要の言い換えにはせず、**対象コンポーネントの仕組みや信頼境界（本来どう動いて安全を保っている箇所か）** を短く説明する（例：ブラウザから `localhost` へのリクエストで `Host` 検証がないと DNS リバインディングで同一生成元ポリシーを迂回できる仕組み、JS VM サンドボックスでホスト側 Realm の `Function` 到達を防ぐ必要がある理由など）。

1. **サマリー**：対象期間（JST）、SaaS関連の注目件数、その日に最優先で確認すべき要点（1〜3行）。
2. **悪用確認済み・緊急注意喚起**：該当する KEV 追加や公的機関・クラウド公式の緊急アラート（CVE ID、対象、悪用状況、**前提知識**、内容と必要な対応・修正版、公式URL）。
3. **注目の高深刻度CVE（SaaS / OSS / インフラ）**：CVE ID、CVSS（版・採点元）、対象パッケージ/製品と影響範囲、**前提知識**、脆弱性の内容と修正バージョン、公式URL。
4. **その他セキュリティニュース・公式発表**：サプライチェーン攻撃、クラウド・開発ツールのセキュリティ発表、公的機関の技術レポート等の要約と公式URL。
5. **補足**（該当がある場合のみ）：取得失敗ソースや未確認事項を1行で添える。
