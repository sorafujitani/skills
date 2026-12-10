# 公式セキュリティ情報ソース一覧

スクリプト（`scripts/fetch_digest.py`）が直接収集する一次情報源と、追加調査・個別確認時に参照する公式ドメインの一覧。

## 1. 公的脆弱性データベース・CERT・政府機関

| 機関・DB | 対象範囲 | 公式URL / フィード | 備考 |
| --- | --- | --- | --- |
| NIST NVD | 全CVE・CVSSスコア | `https://nvd.nist.gov/vuln/detail/<CVE-ID>`<br>API: `https://services.nvd.nist.gov/rest/json/cves/2.0` | 公開直後は `Awaiting Analysis` が多く、CNA/ADP付与の `Secondary` や CVSS v4.0 スコアが先に入る。NVD確定スコアとCNA暫定スコアを区別する。 |
| CVE.org (MITRE / CVE Program) | CVE公式レコード（CNA原文） | `https://www.cve.org/CVERecord?id=<CVE-ID>`<br>API: `https://cveawg.mitre.org/api/cve/<CVE-ID>` | NVDより先に影響バージョンや修正コミットが載ることがある。 |
| CISA KEV | 悪用確認済み脆弱性カタログ | `https://www.cisa.gov/known-exploited-vulnerabilities-catalog`<br>JSON: `https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json` | `dateAdded` は米国東部時間（EST/EDT）の日付。実悪用が確認された最優先対象。 |
| CISA Advisories | 米国CISA注意喚起・ICSアラート | `https://www.cisa.gov/news-events/cybersecurity-advisories`<br>RSS: `https://www.cisa.gov/cybersecurity-advisories/all.xml` | ゼロデイ悪用・重要インフラ製品・脅威アクター分析。 |
| JPCERT/CC | 国内向け注意喚起・週報・インシデント分析 | 注意喚起: `https://www.jpcert.or.jp/` (`https://www.jpcert.or.jp/rss/jpcert.rdf`)<br>Eyesブログ: `https://blogs.jpcert.or.jp/ja/` (`https://blogs.jpcert.or.jp/ja/atom.xml`) | 日本国内で影響が大きい脆弱性の緊急注意喚起と攻撃キャンペーン技術解説。 |
| IPA（情報処理推進機構） | 重要なセキュリティ情報 | `https://www.ipa.go.jp/security/security-alert/`<br>RDF: `https://www.ipa.go.jp/security/rss/alert.rdf` | フィードの `dc:date` は日付粒度（`T00:00:00+09:00`）。 |
| JVN / JVN iPedia | 国内・海外製品の脆弱性対策情報 | JVN: `https://jvn.jp/` (`https://jvn.jp/rss/jvn.rdf`)<br>JVN iPedia: `https://jvndb.jvn.jp/` (`https://jvndb.jvn.jp/ja/rss/jvndb_new.rdf`) | 国内製品（ルーター、産業機器、業務ソフト等）はNVDよりJVNが一次窓口になることが多い。 |
| NCSC-UK / ENISA / NISC | 各国政府・公的CSIRT発表 | NCSC-UK: `https://www.ncsc.gov.uk/`<br>ENISA: `https://www.enisa.europa.eu/`<br>内閣サイバー(NISC): `https://www.nisc.go.jp/` | 国際共同アドバイザリ（NSA/FBI/CISA/NCSC/JPCERT共同署名など）の一次公表元。 |

## 2. OSS・主要ベンダー公式セキュリティアドバイザリ

スクリプト未収録の製品や、上位CVEの修正バージョン・緩和策を深掘りするときは以下の公式ページを確認する。

| ベンダー・エコシステム | 公式セキュリティ情報URL |
| --- | --- |
| GitHub Advisory Database (GHSA) | `https://github.com/advisories`（npm, PyPI, Go, Cargo, Maven, RubyGems, NuGet, Composer 等） |
| OSV.dev (Google Open Source) | `https://osv.dev/`（OSSエコシステム横断の脆弱性・影響コミット範囲） |
| Microsoft (MSRC) | `https://msrc.microsoft.com/update-guide/` / RSS: `https://api.msrc.microsoft.com/update-guide/rss` |
| Apple Security Releases | 日本語: `https://support.apple.com/ja-jp/100100` / 英語(最新反映が早い): `https://support.apple.com/en-us/100100` |
| Google Chrome / Android / Cloud | Chrome: `https://chromereleases.googleblog.com/`<br>Android: `https://source.android.com/docs/security/bulletin`<br>Google Cloud: `https://cloud.google.com/support/bulletins` |
| AWS Security Bulletins | `https://aws.amazon.com/security/security-bulletins/` |
| Linux Kernel CVE Announce | `https://lore.kernel.org/linux-cve-announce/` |
| ネットワーク・境界機器 PSIRT | Cisco: `https://sec.cloudapps.cisco.com/security/center/publicationListing.x`<br>Fortinet: `https://www.fortiguard.com/psirt`<br>Palo Alto Networks: `https://security.paloaltonetworks.com/`<br>Ivanti: `https://www.ivanti.com/security`<br>Cloudflare: `https://blog.cloudflare.com/tag/security/` |

## 3. Web検索で補完するときの検証ルール

Appleの緊急アップデート（公式RSSなし）、大規模インシデント・情報漏えいの公式発表、サプライチェーン攻撃（悪性パッケージ公表など）をWeb検索で補完する場合は次を守る。

1. **二次メディアは発見の入口に限定する**：Security NEXT、ITmedia、BleepingComputer、The Hacker News などで話題を見つけた場合も、記事内のリンクまたは追加検索から**当事者企業の公式プレスリリース、ベンダーPSIRTアドバイザリ、公的機関（JPCERT/CC・IPA・CISA等）の発表ページ**へ遡って事実と日付を確認する。
2. **引用URLは一次情報にする**：回答に載せる根拠リンクは上記の公式ドメイン・当事者公式発表とする。当事者の公式発表がまだ存在しない噂・リーク段階の話は原則載せず、ユーザーから個別に問われた場合のみ「公式発表未確認」と明記する。
