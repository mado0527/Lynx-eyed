# 教室232：カメラ起動コマンド（Windows PowerShell）

11月10日のレビュー用手順は [review-20261110.md](review-20261110.md) を参照してください。朝はダミー、12時以降は実測を取得し、実測に応じて予測を補正します。

現在の配信URL：`http://192.168.0.151:8080/?action=stream`

プロジェクトのフォルダーから実行します。PCからカメラへ接続できるネットワークを使用してください。

```powershell
cd C:\Users\user\Documents\GitHub\Lynx-eyed
```

`.venv` が有効でも無効でも、以下のPython指定で実行できます。
**通常運用は「2. DB保存する」です。** マスクあり・なしのコマンドを選べます。マスクが作成済みなら、毎回作り直す必要はありません。
同じカメラの処理を重ねて起動せず、切り替えるときは先に実行中の処理を停止してください。

## 1. 初回のみ：マスクを作成する

`232-v1.json` がまだない場合に実行します。この操作は範囲の設定だけで、DBには保存しません。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --select-mask .camera-runtime\masks\232-v1.json
```

1. 検知から除外する領域をマウスでドラッグします。人を検知したい範囲は隠さないでください。
2. **Enter / Space** で領域を確定します。必要なら別の領域を追加します。
3. **Esc** で領域選択を終えます。
4. 黒塗りされた確認ウィンドウをクリックし、**S** を押して保存します。
5. `Mask configuration saved` が出れば作成完了です。Ctrl+Cや確認画面のEsc / Qは保存せず終了します。

設定の存在確認：

```powershell
Test-Path .camera-runtime\masks\232-v1.json
```

`True` ならファイルがあります。`Mask file already exists` は既存設定の上書きを防ぐための表示です。
範囲を変更する場合は `--select-mask .camera-runtime\masks\232-v2.json` など新しい名前で作成し、以降の `--mask-config` も同じ名前に変更します。
**カメラの向きや解像度が変わった場合も、範囲を設定し直してください。**

### 保存済みの黒塗り範囲だけを消す

実行中のカメラを **Ctrl+C** で停止し、PowerShellで次を実行します。
`$path` には、現在 `--mask-config` で指定しているファイルを設定してください。

```powershell
$path = '.camera-runtime\masks\232-v1.json'
$mask = Get-Content -LiteralPath $path -Raw -Encoding utf8 | ConvertFrom-Json
$mask.rectangles = @()
$mask | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $path -Encoding utf8
```

保存済みの黒塗り範囲をすべて消し、同じファイルへ上書きします。解像度設定とDBデータは変更しません。
このリセット操作は、毎回同じファイルへ上書きして使えます。設定を残したい場合は、先にファイルをコピーしておいてください。
その後、同じ `--mask-config` の起動コマンドでカメラを起動し直すと、黒塗り範囲がない状態で動作します。

### 黒塗り範囲を選び直す

`--select-mask` は既存ファイルへ上書きできません。範囲をリセットしてもファイル自体は残るため、新しい名前で作成します。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --select-mask .camera-runtime\masks\232-v2.json
```

範囲を選択して **S** で保存したら、通常運用の起動コマンドも新しいファイル名に変更します。
以下は教室232の場所IDが1の場合です。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --mask-config .camera-runtime\masks\232-v2.json --save-db --location-id 1
```

すでに `232-v2.json` がある場合は、`232-v3.json` など未使用の名前にしてください。

## 2. 通常運用：DB保存する（マスクあり・なし）

教室232の場所IDが **1の場合**のコマンドです。教室名232と場所IDは別です。
PCや接続先DBが変わったときは、先に場所IDを確認してください。

```powershell
.\.venv\Scripts\python.exe manage.py shell -c "from crowd_app.models import LocationMaster; print(list(LocationMaster.objects.values('location_id', 'name', 'capacity')))"
```

人数検知・マスク付きプレビュー・DB保存を起動：

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --mask-config .camera-runtime\masks\232-v1.json --save-db --location-id 1
```

- 起動後、最初の正常な推論結果を保存します。以降は保存完了から300秒（5分）後以降に再計測・保存します。
- `DB saved: ... people=9 ...` などが出れば保存成功です。正常に検知した0人も保存します。
- `Waiting for next measurement` は次の計測待ちです。表示の人数は前回の結果で、待機中は検知枠・人数を更新しません。映像にはマスクを適用します。
- 保存先は既存の `.env` とプロセスの環境変数に従います。このコマンドは混雑記録を追加し、混雑予測は生成しません。

映像ウィンドウなしで運用する場合は、同じコマンドの末尾に `--headless` を付けます。

### マスクなしで人数検知・DB保存する

実行中のカメラを **Ctrl+C** で停止してから、次のコマンドを実行します。
以下は教室232の場所IDが1の場合です。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --save-db --location-id 1
```

映像全体を対象に人数検知し、初回と、その後は約5分間隔でDB保存します。
`--mask-config` を付けないため、保存済みのマスク設定は読み込みません。マスク設定ファイル自体は残ります。
映像ウィンドウが不要なら末尾に `--headless` を付けてください。

## 3. 検知確認用：DB保存なしで連続検知する

人数が正しく検知されるか、マスクが人を隠していないかを確認するときだけ使います。
通常運用と同じマスクを使いますが、`--save-db` を付けないためDBへ記録しません。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --mask-config .camera-runtime\masks\232-v1.json
```

こちらは5分待機せず、各フレームで人数検知します。確認後は停止し、「2」のDB保存コマンドへ戻してください。

### マスクなしでYOLOを連続実行する（DB保存なし）

実行中のカメラを **Ctrl+C** で停止してから、次を実行します。人の検知枠を連続して確認したいときに使います。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30
```

映像全体でYOLOによる人数検知を連続実行します。DBへの保存は行いません。
`Inference OK: persons=... (not saved)` が出れば推論成功です。`persons=0` は検知結果が0人という意味で、YOLOが未起動という意味ではありません。
このコマンドには `--capture-only` を付けないでください。付けると映像取得だけになり、YOLOは起動しません。
DB保存ありのコマンドでは計測後に約5分間待機し、その間は検知枠を表示しません。連続検知の確認とDB保存の通常運用を切り替えて使用してください。

## 4. 接続確認用：映像取得だけを試す

マスク・人数検知・DB保存を使わず、カメラへ接続できるかを確認します。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --capture-only
```

`Frame acquired: 1280x720` などが表示されれば取得成功です。

## 5. マスク前後を同じフレームで比較する

マスクによる検知への影響を調べるためのコマンドです。比較画像などをローカルへ保存して終了し、DBには保存しません。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --mask-config .camera-runtime\masks\232-v1.json --compare-mask --headless --max-frames 1 --max-images 1
```

保存先は実行ログで確認できます。`--compare-mask` / `--select-mask` と `--save-db` は併用できません。

## 停止方法

実行中のPowerShellで **Ctrl+C** を押します。映像ウィンドウでは **Q / Esc**、またはウィンドウを閉じても停止します。
停止しても保存済みDBデータは削除されません。

## エラー・ログの見方

### うまくいかない場合

カメラへの接続・映像取得やDB通信が失敗した場合は、ターミナルに「エラーが発生しました」と表示して停止します。通信失敗を0人として保存しません。
Web画面も、DBとの通信失敗時には同じ文言を表示します。開いている画面でPCのネットワーク切断を検出した場合も同じ文言を表示し、再接続すると切断の表示を消します。
ページを開く前にWebサーバーへ接続できない場合は、ブラウザ自身のエラー画面になります。

| 表示 | 意味・対処 |
| --- | --- |
| `Mask file not found` | 指定した設定がありません。「1」で作成・保存し、パスを確認 |
| `Mask file already exists` | 作成済みです。通常起動には `--select-mask` ではなく `--mask-config` を使用 |
| `Mask configuration cancelled` | 設定は保存されていません。確認画面でSを押して保存 |
| `Input open failed` / `Stream timeout` | 配信の起動、IP・ポート、ネットワーク、映像URLを確認 |
| `Exclusion rectangles=0` | 除外領域が0個。必要ならマスク範囲を再設定 |
| `DB writes disabled` | DB保存なしの確認モード |
| `DB saved` | DB保存成功 |
| `Model is missing` | `.camera-runtime\models\yolo11n.pt` を確認 |

接続待ち時間は `--timeout 30` で30秒に指定しています。映像URLにはHTMLの閲覧ページではなく、ストリームを直接返すURLを指定します。
DB保存時のログは `.camera-runtime\logs\recording-*.log` に出力されます。

## 詳細手順

### 運用PCでモザイクのライブ映像を見る

プロジェクトフォルダーでPowerShellを2つ開きます。既に人数計測を起動している場合は、そのプロセスを停止してから `--live` 付きで起動し直します。

1つ目でDjangoを運用PC自身に限定して起動します。

```powershell
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

2つ目でカメラを1回だけ開きます。教室232のレビューは検知用マスクなしです。以下はDB保存なしでYOLOと配信を試す例です。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --measurement-window 5 --interval 10 --live --headless
```

運用PCのブラウザーで [トップ画面](http://127.0.0.1:8000/) →「ライブ映像を見る」を開きます。直接開く場合は [ライブ映像](http://127.0.0.1:8000/live/) です。画面と画像取得用の `/live/frame/` はどちらも運用PCからの直接アクセス専用です。リバースプロキシへの公開は想定していません。

**モザイクの調整**はカメラコマンドの `--mosaic-columns` で行います。初期値64は1280×720の入力で横64×縦36マスです。ブラウザーを実際に使う大きさで開き、座席の並びと人の移動が分かるか、手前に立った人の目鼻や一番近いPCの文字が読めないかを確認してください。細部が残る場合はカメラ側を停止し、同じコマンドに `--mosaic-columns 48` を追加して再確認します。値を小さくするほど粗くなります。これは配信用コピーの設定です。

DB保存に切り替えるときは2つ目を `Ctrl+C` で停止します。上の「2. 通常運用」で教室232の場所IDを確認し、**IDが1の場合**は次のコマンドを使います。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --measurement-window 5 --interval 60 --live --headless --save-db --location-id 1
```

人数は5秒の計測ごとに中央値を決め、保存完了から60秒待ちます。待機中も映像は動きます。カメラプロセスは最新の加工済みJPEGをメモリに1枚保持し、DjangoがPC内の127.0.0.1:18765から取得します。ブラウザーはDjangoにだけ接続します。新しい画像が3秒間届かなければ古い映像を隠し、自動で取得を再試行します。

**終了**はカメラ側、Django側の順に各PowerShellで `Ctrl+C` を押します。カメラ側だけを停止すると、開いているページで「配信停止中」を確認できます。カメラ側を再起動するとページは自動で復帰します。実機のケーブル切断などでFFmpegの読み取りが戻らない場合も、カメラ側のプロセスを起動し直してください。

### レビュー用：マスクなしで5秒間の中央値を使う

レビューではカメラ映像全体を対象に人数を計測します。以下の2つのコマンドはどちらもマスクなしで、そのまま実行できます。`--measurement-window 5` を付けると、約5秒間に運用PCが処理できたフレームから代表人数を決めます。省略すると従来の1フレーム方式です。

まずDB保存なしで試します。次の例は5秒間計測し、終了から10秒待って次の計測を始めます。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --measurement-window 5 --interval 10
```

`Measurement: valid=5 elapsed=5.01s min=6 median=6 max=7 adopted=6` なら、有効5枚の代表人数は6人です。成功した0人も含め、中央値が6.5なら7人を採用します。取得・推論に失敗したフレームは除外し、有効3枚未満の回は `adopted=missing` と表示して保存を見送ります。期限までに始めた最後の推論は完了を待つため、所要時間は5秒を超える場合があります。

確認後はプレビューをQで停止します。教室232の場所IDが1の運用PCで、計測終了・保存完了から60秒待つ場合は次を実行します。

```powershell
.\.venv\Scripts\python.exe tools\camera_preview.py --source "http://192.168.0.151:8080/?action=stream" --timeout 30 --measurement-window 5 --interval 60 --save-db --location-id 1
```

保存は有効な計測1回につき1件で、計測日時は最後に推論が成功したフレームをPCが取得した時刻です。`--interval` の既定値は300秒です。ブラウザー側の自動更新間隔は別の設定です。

### 1フレームと5秒中央値を比較する（録画・DB保存なし）

同じ録画の各5秒区間について、最初の1フレームと最大10フレームの中央値を比較します。
動画パスは実際のファイル名へ置き換えてください。

```powershell
.\.venv\Scripts\python.exe tools\compare_camera_counts.py --video ".camera-runtime\videos\232-review.mp4" --max-windows 12
```

結果フォルダの `truth-template.csv` に目視で確認した実人数を記入し、推論なしで再集計できます。
実人数が未記入なら誤差を0として扱わず、未評価にします。
運用中のカメラ処理・MySQLは変更しません。実時間の5秒待機や通信の遅延は別の検証です。
詳しくは [1フレームと5秒中央値の比較](camera-count-comparison.md) を参照してください。

- [映像取得・人数検知](camera-preview.md)
- [DB保存](camera-recording.md)
- [マスキング](camera-masking.md)
