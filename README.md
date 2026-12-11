# iCloudメール中継 for Muse

iCloudメール（@icloud.com）を、AIアシスタント「Muse」から読めるようにする中継プログラムです。

ポイントは、**App用パスワードをAI側に渡さないこと**。自分のPCで小さな中継プログラムを動かし、パスワードはPCの中だけに置きます。PCとMuseはTailscale経由でつながるので、外のネットワークからは届きません。

解説動画: https://youtu.be/U-LBCh5rRdM

## 仕組み

```
iCloudメール  ←→  自分のPC（中継プログラム）  ←Tailscale→  Muse
                        ↑
              App用パスワードはここだけ
```

できることは3つ、どれも制限付きです。

- **読む**: 既読は付けません（読み取り専用で開き、`BODY.PEEK` で取得）
- **振り分ける**: 移動先は許可リストのフォルダのみ。Message-IDの照合が必須で、一致しないメールは動きません
- **返信する**: 宛先は元の送信者だけ。新規メール送信・完全削除の機能はありません

全リクエストに共有トークン（`X-Relay-Token` ヘッダー）が必要なので、同じTailscaleネットワーク内の他の端末からは使えません。

## 事前準備

- Windows PC（中継を動かす。起動している間だけ連携できます）
- [Tailscale](https://tailscale.com/)（PC側。Muse側も同じネットワークに参加していること）
- Python 3
- Apple Account（App用パスワードの発行用）

## セットアップ

### 1. App用パスワードを作る

1. https://account.apple.com にサインイン
2. 「サインインとセキュリティ」→「App用パスワード」→ 生成（名前は `mail-relay` など）
3. 表示されたパスワードを控える（再表示できません）。通常のApple Accountパスワードは使いません

### 2. 中継スクリプトを設定する（PC側）

`relay/icloud-mail-relay.py` をダウンロードし、メモ帳などで開いて先頭の3行を書き換えて保存します。

```python
EMAIL = "yourname@icloud.com"
APP_PASSWORD = "xxxx-xxxx-xxxx-xxxx"
RELAY_TOKEN = "長いランダム文字列"
```

`EMAIL` は `@icloud.com` のアドレスです（既存の `@me.com` アドレスでも使えます）。

トークンは次のコマンドで生成できます。

```
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

振り分け先フォルダは `ALLOWED_DESTS` で変更できます。必要最小限にしておくのがおすすめです。

> **注意**: パスワードとトークンを書き込んだファイルを、GitHub等にコミット・公開しないでください。編集するのはダウンロードしたPC側のコピーだけです。

### 3. 中継を起動する（PC側）

```
python C:\Users\<ユーザー名>\Downloads\icloud-mail-relay.py
```

「listening on http://100.x.x.x:23375」と出たら起動成功です。このアドレス（PCのTailscale IP）を次のステップで使います。

普段使いでは、タスクスケジューラに登録してログイン時に自動起動させるのがおすすめです。止めるときはウィンドウを閉じるか Ctrl+C。

### 4. Muse側を設定する

Museに、`muse/icloud_mail.py` と次の2つを渡して「iCloudメール連携を設定して」と頼んでください。

- 中継のアドレス: `http://100.x.x.x:23375`（ステップ3で表示されたもの）
- トークン: ステップ2で設定した `RELAY_TOKEN` と同じもの

ヘルパーは環境変数 `ICLOUD_RELAY_URL` / `ICLOUD_RELAY_TOKEN` で設定を受け取ります。Museが接続テスト（healthz → フォルダ一覧 → 受信箱検索）までやってくれるはずです。

## 止まったときの確認順

1. PCは起動しているか（スリープしていないか）
2. Tailscaleは接続されているか
3. 中継ウィンドウに `listening` と出ているか
4. ログインに失敗するなら、App用パスワードの貼り間違いを疑う
5. それでも駄目なら `EMAIL` を `@` より前だけにしてみる
6. 401が返るなら、PC側とMuse側のトークンが一致しているか確認

## 安全策まとめ

- 待ち受けはPCのTailscaleアドレスだけ。LANやインターネットからは届きません
- 全リクエストに共有トークンが必要
- 読み取りで既読は付きません
- 移動先は許可リストのみ＋Message-ID照合必須
- 送信は「受信メールの送信者への返信」のみ。新規送信・完全削除は不可
- App用パスワードはPCの中だけ。Muse側には存在しません

## 注意・免責

- 本ソフトウェアは無保証です。利用は自己責任でお願いします
- メールの移動・送信は取り消しにくい操作です。最初は読み取りだけから始めることをおすすめします
- Muse、iCloud、Tailscale は各社の商標です。本プロジェクトは各社と関係ありません

## ライセンス

MIT License（[LICENSE](LICENSE)）
