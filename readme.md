# Cube J1 MQTT

本プロジェクトは、2025年3月31日にサービスを終了した「NextDrive Cube J1」を活用し、Home Assistant の MQTT デバイスとして利用するためのツールです。

Cube J1 に内蔵されている Wi-SUN モジュール（BP35C0）を利用して、スマートメーター（B ルート）から各種計測値を定期的に取得し、MQTT 経由で Home Assistant へ送信します。

> [!WARNING]
> 本ツールの利用により、機器の動作不良、ネットワーク上のセキュリティリスク等が生じる可能性があります。
> 内容を十分に理解したうえで、利用者ご自身の責任で管理・運用してください。
> 本ツールの利用によって生じたいかなる損害についても、作成者および関係者は責任を負いません。

## 概要

Cube J1 上で専用の MQTT ブリッジプログラム（`mqtt_bridge.py`）が常駐稼働し、スマートメーターのデータを継続的に取得・送信します。
また、Home Assistant の「MQTT 自動検出（MQTT Auto Discovery）」に対応しているため、接続設定を済ませるだけでダッシュボードにセンサーが自動的に登録されます。

> [!NOTE]
> 本ツールを利用する前に、Home Assistant 側で MQTT ブローカー（Mosquitto broker など）の導入および MQTT 統合の設定を完了させておいてください。
> 参考: [MQTT 統合 — Home Assistant ドキュメント](https://www.home-assistant.io/integrations/mqtt/)

<img width="1032" height="504" alt="image" src="https://github.com/user-attachments/assets/daefc3f2-6c8a-416e-b433-1b45349d5f4f" />


## 取得できるセンサー

Home Assistant 上で以下のセンサーとしてデータを取り扱うことができます。

| センサー名 | ECHONET Lite EPC | 単位 | HA device_class |
|---|---|---|---|
| 瞬時電力 | E7 | W | power |
| 積算電力量（正方向） | E0 | kWh | energy (total_increasing) |
| 積算電力量（逆方向） | E3 | kWh | energy (total_increasing) |
| 瞬時電流 R相 | E8（上位2バイト） | A | current |
| 瞬時電流 T相 | E8（下位2バイト） | A | current |
| 1分積算電力量（正方向） | D0 | kWh | energy (total_increasing) |
| 1分積算電力量（逆方向） | D0 | kWh | energy (total_increasing) |
| 定時積算電力量（正方向） | EA | kWh | energy (total_increasing) |
| 定時積算電力量（逆方向） | EB | kWh | energy (total_increasing) |
| 積算電力量有効桁数 | D7 | - | - |
| 動作状態 | 80 | - | - |
| 異常発生状態 | 88 | - | - |
| 規格バージョン | 82 | - | - |
| メーター日付 | 98 | - | - |
| メーター時刻 | 97 | - | - |
| 1分積算電力量の計測日時 | D0 | - | - |
| 定時積算電力量（正方向）の計測日時 | EA | - | - |
| 定時積算電力量（逆方向）の計測日時 | EB | - | - |

また、接続時に一度だけ取得される「変化しない情報」として以下のセンサーも登録されます。

| センサー名 | ECHONET Lite EPC | 単位 | HA device_class |
|---|---|---|---|
| 設置場所 | 81 | - | - |
| 識別番号 | 83 | - | - |
| メーカーコード | 8A | - | - |
| 製造番号 | 8D | - | - |
| Bルート識別番号（第2世代メーターのみ） | C0 | - | - |

※ 係数（EPC: D3）および積算電力量単位（EPC: E1）も自動で取得し、積算電力量の正確な kWh 換算に適用します。
※ 起動時に Get プロパティマップ（EPC: 9F）を取得し、スマートメーターが対応している追加 EPC のみを定期取得します。対応していない場合は従来の基本センサーのみ取得します。
※ 上記の「変化しない情報」（81 / 83 / 8A / 8D / C0）は Wi-SUN 接続時に 1 回だけ取得し、retain 付きで送信します。識別番号（17バイト）と Bルート識別番号（16バイト）は 1 フレームに収まらないため、毎回のポーリングに含めると取得のたびに往復が 2 回増えてしまうためです。Home Assistant を再起動しても、retain されているため値は保持されます。

## オンデマンド取得ボタン

ポーリング間隔（`poll_interval`）を待たずに、その場でスマートメーターから値を取得するためのボタンを Home Assistant 上に自動登録します。

| ボタン名 | 取得する内容 | 対象 EPC |
|---|---|---|
| Refresh Instantaneous Values | 瞬時電力・瞬時電流 | E7, E8 |
| Refresh Cumulative Energy | 積算電力量（正/逆）・定時積算電力量 | E0, E3, EA, EB |
| Refresh One Minute Energy | 1分積算電力量 | D0 |
| Refresh All | 定期ポーリングと同じ全項目 | 定期取得対象すべて |

※ 積算電力量系のボタンは、kWh 換算のため係数（D3）と積算電力量単位（E1）も併せて取得します。
※ Get プロパティマップ（EPC: 9F）の結果に応じて、そのスマートメーターで取得できない項目のボタンは登録されません（例：1分積算電力量に非対応の第1世代メーターでは Refresh One Minute Energy は表示されません）。
※ 連打による Wi-SUN のデューティサイクル超過を避けるため、オンデマンド取得は **10 秒に 1 回**までに制限されます。制限中の押下は破棄されず、次に実行可能になったタイミングで処理されます。同じボタンを連続して押した場合は 1 回にまとめられます。

## 導入方法

Cube J1 は USB メモリ内の特定ファイル構成を検出すると自動的にスクリプトを実行する仕組みを持っています。
リポジトリの内容をそのまま USB メモリ直下へコピーし起動するだけでセットアップが完了します。

### 手順

1. 本リポジトリをダウンロード（Clone）する。
2. `production_tool/wpa_supplicant.conf` を編集して、Wi-Fi の SSID とパスワードを設定する。
   （SSID・パスワードが分からない場合や、あとからスマホで設定したい場合は**編集せずそのまま**で構いません。詳細は[スマホだけで Wi-Fi を設定する](#スマホだけで-wi-fi-を設定する初回セットアップ)を参照してください。）
3. 必要に応じて `production_tool/config.json` の `web_user` / `web_pass` を変更する。B ルートや MQTT の設定は初回起動後に Web UI から入力できます。
4. **FAT32 形式**でフォーマットされた USB メモリを用意し、`CubeJMTS.txt` と `production_tool/` ディレクトリを、USB メモリの直下（ルートディレクトリ）にコピーする。
5. Cube J1 に USB メモリを挿入し、電源を入れる。
6. 自動的にスクリプトが実行されます。セットアップが完了すると、**本体の LED が白色に 10 回点滅**します。また、Wi-Fi 接続が成功すると、LED は緑色に点灯します。
7. `http://<Cube-J1 の IP アドレス>:8080/` にアクセスし、B ルート認証情報と MQTT 接続先を設定して保存する。

設定保存後、MQTT ブリッジが再起動し、スマートメーターからのデータ取得と Home Assistant への送信が開始されます。
また、Cube J1 の IP アドレスに対して `http://<Cube-J1 の IP アドレス>:8080/` へアクセスすると、Web ブラウザから `config.json` を編集できます。
初期ログインはユーザー名 `admin`、パスワード `cubej1` です。運用前に `web_user` / `web_pass` を変更してください。
同じ画面では MQTT 接続状態、Wi-SUN 接続状態、最終取得時刻、最終取得値、取得対象 EPC などのステータスも確認できます。
機械的に取得したい場合は `http://<Cube-J1 の IP アドレス>:8080/status.json` を参照できます。
Web UI の OTA Update から `cube-j1-mqtt-update.zip` をアップロードすると、`mqtt_bridge.py`・`config_server.py`・`disable_p2p_ap.sh` を本体上で更新できます。

※ 設定を再度変更したい場合は、Web UI から変更するか、USB メモリ内のファイルを編集して Cube J1 に挿入し、電源を再投入してください。

> [!TIP]
> セットアップ完了後は USB メモリを本体に挿したままにしておく必要はありません。`mqtt_bridge.py` や `config_server.py`、設定（`config.json`）は本体内の `/data/local/` に保存され、サービスの自動起動も本体側の init 設定（`/system/etc/init/`）と Android のプロパティ永続化によって行われるため、USB メモリの有無に関係なく再起動後も維持されます。OTA Update で適用した内容も同様に本体内に残ります。
> むしろ USB メモリを挿したままにしておくと、何らかのタイミングで自動実行スクリプトが再度走り、USB 内の古い `config.json` や `mqtt_bridge.py` / `config_server.py` で本体内の設定・ファイルが上書きされてしまう場合があるため、セットアップ完了後は取り外しておくことを推奨します。

### config.json の設定

設定ファイル（`config.json`）の記入例および各項目の説明です。

```json
{
    "br_id":          "",
    "br_pwd":         "",
    "mqtt_host":      "",
    "mqtt_port":      1883,
    "mqtt_user":      "",
    "mqtt_pass":      "",
    "device_id":      "cubej1",
    "serial_port":    "/dev/ttyS1",
    "poll_interval":  60,
    "web_port":       8080,
    "web_user":       "admin",
    "web_pass":       "cubej1",
    "log_max_bytes":  10485760,
    "adb_enabled":    true,
    "pan_cache_enabled": true,
    "scan_duration_start": 4,
    "scan_duration_max": 10,
    "join_timeout": 90,
    "response_timeout": 15,
    "property_map_max_retries": 3,
    "property_map_retry_delay": 3,
    "request_interval_ms": 0,
    "max_consecutive_timeouts": 3,
    "wisun_retry_delay": 60,
    "locked_mode":    false
}
```

| キー | 説明 |
|---|---|
| `br_id` | スマートメーターの B ルート認証 ID（32 文字） |
| `br_pwd` | スマートメーターの B ルートパスワード（12 文字） |
| `mqtt_host` | Home Assistant が動作しているサーバー・端末の IP アドレス |
| `mqtt_port` | MQTT ブローカーのポート番号（デフォルトは `1883`） |
| `mqtt_user` / `mqtt_pass` | MQTT ブローカーの認証情報（設定していない場合は空文字 `""` で可） |
| `device_id` | HA 上のデバイス識別子。 |
| `serial_port` | Wi-SUN モジュールのシリアルデバイス指定。通常は変更不要（`/dev/ttyS1`） |
| `poll_interval` | スマートメーターへデータを取得しに行くポーリング間隔（秒） |
| `web_port` | 設定用 Web UI の待受ポート番号（デフォルトは `8080`） |
| `web_user` / `web_pass` | 設定用 Web UI の Basic 認証情報 |
| `log_max_bytes` | `mqtt_bridge.log` / `serial.log` のローテーションしきい値（バイト、デフォルトは `10485760` = 10MB）。上限到達時に `.1` へ退避し、旧 `.1` は削除します |
| `adb_enabled` | ADBのネットワーク経由アクセス（TCPポート `5555`）の有効/無効（デフォルトは `true`）。本ツールはLAN内での運用を前提としているため既定で有効ですが、Web UIから無効化できます |
| `pan_cache_enabled` | 前回接続に成功した PAN 情報（チャンネル・PAN ID・MACアドレス）を `/data/local/pan_cache.json` に保存し、次回以降の接続でPANスキャンを省略する（デフォルトは `true`）。詳細は「PAN 情報のキャッシュ」を参照 |
| `locked_mode` | LAN外運用向けのロックモード（デフォルトは `false`）。USBインストール時にのみ設定可能で、Web UIからは変更できません。詳細は「運用環境について（LAN内 / LAN外）」を参照 |

### Wi-SUN のタイムアウト・リトライ設定

電波状況が悪い環境向けに、Wi-SUN 接続まわりのタイムアウトとリトライ回数を `config.json`（および Web UI の Config → Wi-SUN Tuning）から調整できます。**すべてデフォルトのままで通常は問題ありません。** 値を大きくすると弱い電波に対する耐性は上がりますが、その分だけ異常時の復帰が遅くなります。

| キー | デフォルト | 範囲 | 説明 |
|---|---|---|---|
| `scan_duration_start` | `4` | 2〜14 | PAN スキャン（`SKSCAN`）の最初の duration パラメータ |
| `scan_duration_max` | `10` | 2〜14 | PAN が見つからない場合、duration を 1 ずつ増やしながらこの値まで再試行する |
| `join_timeout` | `90` | 10〜600 | `SKJOIN` 後、PANA 接続完了（`EVENT 25`）を待つ秒数 |
| `response_timeout` | `15` | 3〜120 | ECHONET Lite の Get に対する応答（`ERXUDP`）を待つ秒数 |
| `property_map_max_retries` | `3` | 1〜10 | Get プロパティマップ（EPC: 9F）の取得試行回数。すべて失敗した場合は基本 EPC のみをポーリングする |
| `property_map_retry_delay` | `3` | 0〜120 | 上記リトライの間隔（秒） |
| `request_interval_ms` | `0` | 0〜10000 | 分割された Get リクエスト間に挿入する待ち時間（ミリ秒）。連続要求に弱いメーター向け |
| `max_consecutive_timeouts` | `3` | 1〜50 | 応答なしがこの回数連続したら Wi-SUN を強制的に再接続する |
| `wisun_retry_delay` | `60` | 10〜3600 | Wi-SUN 接続に失敗した場合の再試行間隔（秒） |

※ `scan_duration_max` は `scan_duration_start` 以上である必要があります（保存時に検証されます）。

`br_id`、`br_pwd`、`mqtt_host` が未設定の場合、MQTT ブリッジはスマートメーター接続を開始せず、Web UI 上に `Configuration: required` と不足項目を表示して待機します。
Web UI で保存すると、通常は MQTT ブリッジが自動的に再起動して設定を反映します。

> [!CAUTION]
> 設定用 Web UI は HTTP で待ち受けるため、B ルート認証情報や MQTT パスワードを扱う画面を LAN 内に公開します。
> インターネットへ直接公開せず、信頼できるローカルネットワーク内で利用してください。

## スマホだけで Wi-Fi を設定する（初回セットアップ）

自宅 Wi-Fi の SSID・パスワードが分からない場合や、USB メモリを編集せずに設定したい場合は、`production_tool/wpa_supplicant.conf` を**同梱のまま（`ssid="ssid"` のプレースホルダのまま）**でセットアップできます。

Cube J1 が標準で備えている Wi-Fi Direct アクセスポイント（`CubeJ-xxxxxx`）経由で設定画面にアクセスし、そこから自宅 Wi-Fi を設定します。

### 手順

1. `wpa_supplicant.conf` を編集せずに USB メモリでセットアップし、電源を入れる。
2. セットアップ完了後（LED が白色に10回点滅）、スマホの Wi-Fi 設定から **`CubeJ-xxxxxx`** に接続する（パスフレーズ: **`12345678`**）。
3. 多くの端末では「インターネットに接続していません」という通知やログイン画面が自動的に表示されます。表示されない場合はブラウザで **`http://192.168.100.1/`** を開いてください。
4. ユーザー名・パスワード（初期値 `admin` / `cubej1`）を入力する。
5. 自宅 Wi-Fi の SSID とパスワードを入力して「Connect」を押す。
6. 接続に成功すると LED が緑色に点灯し、**セットアップ用アクセスポイントは自動的に停止**します。以後は `http://<Cube J1 の IP アドレス>:8080/` から通常の設定画面を利用してください。

> [!WARNING]
> 接続できる Wi-Fi は **2.4GHz 帯の SSID のみ**です。5GHz 専用の SSID には接続できません。

### セットアップ用アクセスポイントの制限

このアクセスポイントのパスフレーズ **`12345678` は全個体共通の固定値で、公開されています**。つまり電波の届く範囲にいる第三者は誰でも接続できます。そのため以下の制限を設けています。

| 項目 | 挙動 |
|---|---|
| 公開範囲 | **Wi-Fi 設定フォームのみ**。ステータス・設定（Bルート認証情報／MQTTパスワード）・ログ・OTA は `403` を返し、このAP経由では一切参照できません |
| 認証 | Wi-Fi 設定フォームにも Basic 認証が必要です。フォーム自体は秘密を含みませんが、無認証にすると第三者が本機を自分のアクセスポイントに接続させ、そのネットワーク上で設定画面全体（Bルート認証情報を含む）に到達できてしまうためです |
| 有効期間 | **自宅 Wi-Fi が未設定のときだけ**有効です。接続に成功した時点で停止し、以後の起動でも停止したままになります |
| 待受ポート | セットアップ中のみ、本体標準の nginx を停止してポート `80` を使用します。Wi-Fi 設定完了後は nginx を復帰させます |

> [!NOTE]
> ポート `80` を使うのは、`http://192.168.100.1:8080/` の `:8080` を付け忘れると本体標準の nginx が `404` を返し、「サーバは応答しているのにページが無い」という紛らわしい状態になるためです（実際に検証中に発生しました）。
> また、セットアップ中は DNS も本機が応答するようになり、スマホのキャプティブポータル検出（`/generate_204` 等）に応答します。これがないと「インターネットなし」と判定され、通信がモバイル回線側にルーティングされて設定画面に到達できないことがあります。

### Wi-Fi 設定をあとから変更する

自宅 Wi-Fi 接続後は、Web UI の **Config → Wi-Fi** から SSID・パスワードを変更できます。

> [!CAUTION]
> 誤った認証情報を保存すると本機はネットワークから到達できなくなります。その場合は次回起動時にセットアップ用アクセスポイントが再び有効になるので、上記の手順で設定し直してください。それでも復旧しない場合は USB メモリでの再セットアップが必要です。

## PAN 情報のキャッシュ

Wi-SUN の PAN スキャン（`SKSCAN`）は 1 回あたり 30〜60 秒、リトライが入るとさらに時間がかかります。スマートメーターは移動しないため、接続に成功した PAN 情報（チャンネル・PAN ID・MAC アドレス）を `/data/local/pan_cache.json` に保存し、次回以降の起動・再接続ではスキャンを省略してそのまま `SKJOIN` を試みます（`pan_cache_enabled`、デフォルト有効）。

キャッシュされた PAN での接続に失敗した場合は、キャッシュを破棄して通常どおりフルスキャンを実行し、成功した PAN を新たに保存します。したがってチャンネル変更やメーター交換が起きても自動的に復旧します。

Web UI の Status パネルには、その接続でキャッシュとスキャンのどちらを使ったかが `PAN source`（`cache` / `scan`）として表示されます。

> [!NOTE]
> Web UI の `Rescan Wi-SUN` は、ブリッジを再起動する前にこのキャッシュを削除します。設置場所を変えて LQI を比較したい場合は、この操作で確実に再スキャンが走ります。
> `pan_cache_enabled` を無効にすると、次回のブリッジ起動時に既存のキャッシュファイルも削除されます。

## OTA 更新

設定用 Web UI には OTA Update パネルがあります。
GitHub Releases または GitHub Actions の artifact から取得した `cube-j1-mqtt-update.zip` をアップロードすると、パッケージに含まれるファイルを Cube J1 本体上へ反映し、対応するサービスのみを再起動します（`mqtt_bridge.py`→`mqtt_ha_bridge`、`config_server.py`→`cubej_web_ui`、`disable_p2p_ap.sh`→`disable_p2p_ap`）。パッケージは対象を1ファイルだけに絞ることもできます。
`config.json` は OTA パッケージに含めず、本体上の設定を保持します。
適用前のファイルは `.bak` として退避され、適用中に失敗した場合は自動的にロールバックを試みます。
Web UI の `Rollback OTA` から、直前のバックアップへ手動で戻すこともできます。
直近の適用ログは OTA Update パネルに表示されます。

更新パッケージはタグを push すると GitHub Actions で自動生成され、Release asset として添付されます。
手元で作成する場合は以下を実行します。

```sh
python3 scripts/make_ota_package.py --version v1.0.0 --output dist/cube-j1-mqtt-update.zip
```

OTA パッケージには `manifest.json` が含まれ、Web UI 側でパッケージ名、形式、更新対象パス、SHA-256 を検証してから適用します。
更新対象パスとその適用後に再起動するサービスは Web UI 側のコードに固定で持たせており、`manifest.json` の内容では指定できません（manifestに任意の動作を書かせると、それ自体が任意コード実行の入力になってしまうため）。
現在の実装では `/data/local/mqtt_bridge.py`・`/data/local/config_server.py`・`/data/local/disable_p2p_ap.sh` の3つのみが更新対象として許可されています。
また、`device` と `min_installer_format` による互換性チェックを行います。
初回USB導入時には `production_tool/VERSION` の内容が `/data/local/cube-j1-mqtt.version` に保存され、OTA後は適用したパッケージバージョンに更新されます。

> [!NOTE]
> OTAが更新できるのは `/data/local/` 配下の**既存ファイルの内容**のみで、`/system/etc/init/` への新規initサービスの登録はできません。
> v1.1.5 より前にUSBインストールし、それ以降OTAのみで更新してきた機体は `disable_p2p_ap` サービス自体が存在しないため、OTAで `disable_p2p_ap.sh` を受け取っても工場出荷時P2P/AP（`CubeJ-xxxxxx`）は無効化されません。有効にするにはUSBメモリでの再インストールが必要です（新規インストールであれば最初から正しく登録されるため、この問題は発生しません）。

## 運用環境について（LAN内 / LAN外）

本ツールは**信頼できるLAN内での運用を前提**として設計されています。設定用 Web UI の認証は Basic 認証＋平文 HTTPであり、ADB（ポート `5555`）もデフォルトで有効です。これは「同じLANに居る相手は信頼する」という前提に基づくもので、デバイス単体でネットワーク越しの悪意ある第三者を想定した防御は行っていません。通常はインターネットへ直接公開せず、信頼できるローカルネットワーク内で利用してください。

### LAN外で運用する場合（ロックモード）

やむを得ずLAN外（ポート開放やリバースプロキシ経由など）で運用する場合は、USBインストール時に `production_tool/config.json` で `locked_mode` を有効にできます。
`locked_mode` はWeb UI経由では変更できません（通常の設定項目とは別に保持され、`/save`・`/config/import`のいずれからも書き込めません）。有効・無効を変更したい場合はUSBメモリでの再インストールが必要です。

`locked_mode` を有効にすると、以下が無効化されます。

| 無効化される機能 | 理由 |
|---|---|
| OTA更新（`/ota/upload`・`/ota/rollback`） | Web UI認証が破られた場合の、任意コード実行・root権限取得の経路を塞ぐ |
| ADBのネットワーク経由アクセス（ポート `5555`、`adb_enabled`設定に関わらず強制的に無効） | 認証を経由しないroot shellアクセスの経路を塞ぐ |
| 設定の表示・編集（`GET /config.json`、Web UI の設定フォーム） | `br_id`/`br_pwd`/`mqtt_pass`等の認証情報の漏洩を防ぐ（フォームは`type="password"`の項目でもHTMLの`value`属性に平文の値を埋め込むため、表示自体が漏洩経路になる） |
| `serial.log`の閲覧 | Wi-SUN接続時に送信される`SKSETPWD`/`SKSETRBID`コマンドが、Bルートの認証情報を含んだ生のシリアル通信として記録されているため（`mqtt_bridge.log`はコマンド名のみのログで値を含まないため対象外） |

ステータス・計測値表示、`mqtt_bridge.log`、再起動・Wi-SUN再スキャンといった操作は`locked_mode`でも引き続き利用できます。ただし**いずれの画面も認証は無効化されません**。瞬時電力等の計測値は在宅・外出パターンの推測につながる情報であり、認証なしで公開すると空き巣等の実害に直結しうるため、ステータス表示も常にBasic認証が必須です。

> [!CAUTION]
> `locked_mode`は「認証が破られた後の被害範囲」を絞るための機能であり、**Basic認証の通信経路自体（平文HTTP）を保護するものではありません**。LAN外で運用する場合は、VPN（Tailscale等）やCloudflare Tunnelなどで通信経路自体を暗号化することを前提としてください。
> また、`web_user`/`web_pass`をデフォルトのまま運用しないことも利用者の責任です。本ツールは`locked_mode`有効時にデフォルト認証情報のままであることを検出・警告する機能を持ちません。

## 設定のバックアップと復元

Web UI の Config Backup パネルから、現在の `config.json` をダウンロードできます。
同じパネルから `config.json` をインポートすると、Web UI と同じバリデーションを通したうえで保存し、MQTT ブリッジを再起動します。

## LED のステータス表示

Cube J1 の RGB LED は、動作状態に応じて以下のように発光・点滅します。

| 状態 | LED の動き |
|---|---|
| Wi-Fi 接続待ち（セットアップ時） | 青色で点滅（最大 5 分間） |
| セットアップ完了時 | 白色で点滅（10回） |
| Wi-SUN コマンド送信中（SKSTACK） | 緑色と青色が交互に点滅（0.2 秒間隔） |
| PANA 接続待機中（SKJOIN） | 緑色と青色が交互に点滅（0.2 秒間隔） |
| データ取得・MQTTパブリッシュ中 | 青色で点灯 |

## システムの内部動作・仕様

技術要件等をメモとしてまとめます。

### セットアップ時の動作

USB メモリ挿入時に Cube J1 が自動実行するメインスクリプト（`production_tool`）は、以下の処理を順に行っています。

1. **ADB の TCP 有効化**: ポート `5555` で ADB 接続を受け付けるように設定（本ツールはLAN内での運用を前提としているため既定で有効。Web UIの `adb_enabled` から後で無効化できます。`config.json` で `locked_mode` を有効にしている場合はこの手順自体をスキップします）
2. **Wi-Fi 設定**: `wpa_supplicant.conf` をシステムに配置してネットワークを再起動し、Wi-Fi 接続が完了するまで LED を青色で点滅させて待機（最大 5 分、タイムアウト後も処理は続行）
3. **ブリッジプログラムと設定 Web UI の配置**: `config.json`、`mqtt_bridge.py`、`config_server.py`、`disable_p2p_ap.sh`、`led_effect.sh`、`VERSION`（`/data/local/cube-j1-mqtt.version`）を `/data/local/` ディレクトリへコピー
4. **競合サービスの停止**: Wi-SUN モジュール（`/dev/ttyS1`）を占有してしまう既存サービス（`wisund`、`NDEcLiteAgent`）を停止し、以後の起動を無効化
5. **init サービスの登録**: 再起動後もプログラムが自動起動するよう、`mqtt_ha_bridge.rc`・`config_server.rc`・`disable_p2p_ap.rc` を `/system/etc/init/` へ配置
6. **ブリッジと設定 Web UI の即時起動**: `mqtt_ha_bridge` サービスとして `mqtt_bridge.py`、`cubej_web_ui` サービスとして `config_server.py` を起動開始
7. **工場出荷時 P2P/AP の制御**: Wi-Fi Direct/P2P AP（`CubeJ-xxxxxx`）を `disable_p2p_ap.sh` で制御します（`disable_p2p_ap` サービスとして毎回の起動時に判定）。自宅 Wi-Fi が設定済みなら停止、未設定ならセットアップ用APとして残します。このAPのWPA2パスフレーズは **`12345678` という固定値**であり、常時発信したままにすると電波の届く範囲の第三者が本体のWeb UI（Bルート認証情報とMQTTパスワードを含む）やADB（ポート`5555`）へ到達できてしまうため、不要になった時点で停止します。詳細は[スマホだけで Wi-Fi を設定する](#スマホだけで-wi-fi-を設定する初回セットアップ)を参照
8. **完了通知**: `led_effect.sh` を呼び出し、LED を点滅させてセットアップ完了を通知

### ファイル構成

```text
production_tool/
├── production_tool          # メインとなる自動実行セットアップスクリプト
├── mqtt_bridge.py           # Wi-SUN ↔ ECHONET Lite ↔ MQTT のブリッジプログラム本体
├── config_server.py         # config.json を編集するための設定用 Web UI
├── led_effect.sh            # RGB LED の点灯・点滅を制御するスクリプト
├── config.json              # 接続先などを指定する設定ファイル（要編集）
├── VERSION                  # 初回導入時に記録する本ツールのバージョン
├── wpa_supplicant.conf      # Wi-Fi の接続先情報を指定する設定ファイル（要編集）
├── mqtt_ha_bridge.rc        # ブート時にブリッジを自動起動させるための init スクリプト
├── config_server.rc         # ブート時に設定用 Web UI を自動起動させるための init スクリプト
├── disable_p2p_ap.sh        # 工場出荷時の P2P/AP（CubeJ-xxxxxx）を停止するスクリプト
├── disable_p2p_ap.rc        # ブート時に disable_p2p_ap.sh を自動実行させるための init スクリプト
├── wisund_disabled.rc       # 標準の wisund サービスを無効化するための RC ファイル
└── ndeclite_disabled.rc     # 標準の NDEcLiteAgent を無効化するための RC ファイル
```

### 技術仕様詳細

- **実行環境**: Cube J1 上の Android 系 Linux（Python 2.7 にて動作）
- **依存ライブラリ**: Python 2.7 標準ライブラリのみを使用（`termios`, `socket`, `struct`, `select`, `json`, `threading` など）。`pyserial` や `paho-mqtt` 等の外部ライブラリは不要です。
- **シリアル通信**: `termios` にて raw モードを設定し、115200 bps で通信します。
- **MQTT 実装**: MQTT 3.1.1 の仕様に基づきソケット通信を用いて独自実装（QoS 0、TCP keepalive 対応、自動再接続機能あり）。受信専用スレッドがブローカーからのパケット（PINGRESP・ボタン押下の PUBLISH）を処理し、`cubej/{device_id}/command/+` を SUBSCRIBE します。シリアルポートの操作はメインループのみが行い、受信スレッドは取得要求をキューに積むだけです。LWT（Last Will and Testament）にも対応し、ブリッジが正常な切断処理を経ずに落ちた場合、ブローカーが `cubej/{device_id}/status` を自動的に `offline` にします（再接続時は `online` を再送）。HA discovery の各センサーにも `availability_topic` を設定しているため、ブリッジが落ちると該当エンティティが自動的に「unavailable」表示になります。
- **設定 Web UI**: Python 2.7 標準ライブラリのみで実装した HTTP サーバーを `web_port` で待ち受け、Basic 認証後に `/data/local/config.json` を編集できます。
- **ステータス表示**: MQTT ブリッジが `/data/local/mqtt_status.json` を更新し、設定 Web UI が接続状態、最終取得値、取得対象 EPC、最終エラーなどを表示します。`/status.json` から JSON としても取得できます。
- **Wi-SUN 接続**: PAN スキャンを実行し、最も LQI（リンク品質）の良い PAN を自動選択します。選択した PAN は `/data/local/pan_cache.json` に保存され、次回以降はスキャンを省略して再接続します（失敗時は自動でフルスキャンにフォールバック）。
- **対応 EPC の自動判定**: Get プロパティマップ（EPC: 9F）を起動時および再接続時に取得し、対応している追加項目だけをポーリング対象にします。このうち接続中に変化しない識別情報（81 / 82 / 83 / 8A / 8D / C0）はポーリング対象から外し、接続確立後に 1 回だけ取得して retain 付きで送信します。Web UI の Status パネルには `Polling EPCs` と `Static EPCs` として区別して表示されます。
- **動作ログ**: ブリッジの動作ログは本体内の `/data/local/mqtt_bridge.log` に追記されます。`log_max_bytes`（デフォルト 10MB）を超えると `.1` へローテーションされ、ディスク使用量は最大でおよそ 2 倍に収まります（`serial.log` も同様）。

### MQTT トピック構造

| 用途 | トピック |
|---|---|
| HA auto-discovery（センサー） | `homeassistant/sensor/{device_id}/{sensor_id}/config` |
| HA auto-discovery（ボタン） | `homeassistant/button/{device_id}/{button_id}/config` |
| オンデマンド取得コマンド（Subscribe） | `cubej/{device_id}/command/{button_id}` |
| 瞬時電力 | `cubej/{device_id}/power` |
| 積算電力量（正方向） | `cubej/{device_id}/energy_forward` |
| 積算電力量（逆方向） | `cubej/{device_id}/energy_reverse` |
| 瞬時電流 R相 | `cubej/{device_id}/current_r` |
| 瞬時電流 T相 | `cubej/{device_id}/current_t` |
| 1分積算電力量（正方向） | `cubej/{device_id}/one_minute_energy_forward` |
| 1分積算電力量（逆方向） | `cubej/{device_id}/one_minute_energy_reverse` |
| 定時積算電力量（正方向） | `cubej/{device_id}/fixed_time_energy_forward` |
| 定時積算電力量（逆方向） | `cubej/{device_id}/fixed_time_energy_reverse` |
| 積算電力量有効桁数 | `cubej/{device_id}/effective_digits` |
| 動作状態 | `cubej/{device_id}/operation_status` |
| 異常発生状態 | `cubej/{device_id}/fault_status` |
| 規格バージョン | `cubej/{device_id}/standard_version` |
| メーター日付 | `cubej/{device_id}/meter_date` |
| メーター時刻 | `cubej/{device_id}/meter_time` |
| 1分積算電力量の計測日時 | `cubej/{device_id}/one_minute_timestamp` |
| 定時積算電力量（正方向）の計測日時 | `cubej/{device_id}/fixed_time_forward_timestamp` |
| 定時積算電力量（逆方向）の計測日時 | `cubej/{device_id}/fixed_time_reverse_timestamp` |
| 設置場所 | `cubej/{device_id}/installation_place` |
| 識別番号 | `cubej/{device_id}/identification_number` |
| メーカーコード | `cubej/{device_id}/maker_code` |
| 製造番号 | `cubej/{device_id}/serial_number` |
| Bルート識別番号 | `cubej/{device_id}/broute_id_number` |
| ブリッジ状態 | `cubej/{device_id}/bridge_status` |
| OTA状態 | `cubej/{device_id}/ota_status` |
| Availability（LWT、`online`/`offline`） | `cubej/{device_id}/status` |

## 参考記事

Cube J1 のソフトウェア内部構造や、USB メモリを用いたスクリプト自動実行の仕組みについては、以下の記事で詳しく解説しています。

- [NextDrive Cube J1を分解せずにrootを取りたい！ - Zenn](https://zenn.dev/tsuyopon123/articles/cube-j1-root)

## トラブルシューティング

システムの状態や不具合の原因は、ADB 経由でログを確認することでデバッグが可能です。

```sh
# Cube J1 の IP アドレスに対し、ポート 5555 で ADB 接続
adb connect <Cube-J1 の IP アドレス>:5555

# 最新の動作ログを出力
adb shell cat /data/local/mqtt_bridge.log

# 最新のステータスを出力
adb shell cat /data/local/mqtt_status.json

# 設定用 Web UI のログを出力
adb shell cat /data/local/config_server.log

# 実行中の Python プロセスを確認 (mqtt_bridge.py / config_server.py が動いているかどうか)
adb shell ps | grep python

# 設定用 Web UI を再起動
adb shell stop cubej_web_ui
adb shell start cubej_web_ui

# MQTT ブリッジを再起動
adb shell stop mqtt_ha_bridge
adb shell start mqtt_ha_bridge
```
