# ccmux-jump

[English](README.md)

AI エージェントに作業を任せて並列で開発することが増え、どのディレクトリで何をしてもらっていたか、
分からなくなることがありました。各エージェントの状況を一箇所で確認し、必要なときにそのタブへ
戻れるようにしたくて、このツールを作りました。

自分の Windows＋WSL＋WezTerm＋tmux 環境に合わせた、かなり用途の限られるツールですが、
同じような環境で作業している誰かの役に立てばうれしいです。

tmux のポップアップから AI エージェントを探し、**接続済みの WezTerm または Windows Terminal のタブへ移動**する
ツールです。移動元タブの tmux セッションは維持します。

対象環境は **Windows＋WSL** です。
[ccmux](https://github.com/epilande/ccmux) の情報を Python で取得し、
[fzf](https://github.com/junegunn/fzf) で一覧・検索・プレビューを表示します。
ccmux 本体の変更や WezTerm の Lua 設定追加は不要です。ccmux とは独立したプロジェクトです。

## できること

- 状態、エージェント名、プロジェクト、ブランチ、作業概要、ディレクトリを一覧表示
- 応答待ちを優先表示し、選択中の tmux ペインの画面をプレビュー
- ccmux に合わせて状態を色分け（応答待ち: 赤、作業中: オレンジ、待機中: 灰色）し、透過背景を保ったままプレビュー元の文字色を表示
- ポップアップを開いている間、3秒ごとに一覧とプレビューを更新
- 起動元の端末アプリに、選択したセッションを表示するタブがあれば、そのタブへ移動
- 接続済みタブがなければ、移動元と同じウィンドウに新しいタブを作って接続

表示は独自の fzf 画面です。エージェントの検出や状態の判定には ccmux を利用します。

## 必要なもの

| 技術 | 条件 |
| --- | --- |
| 環境 | WezTerm または Windows Terminal から起動したローカル WSL |
| Python | WSL 内の 3.10 以上。標準ライブラリのみ、pip パッケージ不要 |
| tmux | ポップアップと `run-shell -C` 対応版。3.7c で検証 |
| fzf | 0.73.0 以上。0.74.4 で検証 |
| ccmux | `ccmux show --json` が動作すること。1.4.3 で検証 |
| WezTerm | WSL Interop が有効で、Windows CLI の `list`、`activate-pane`、`spawn` が使えること |

Windows Terminal では `wt.exe` と、UI Automation を使える Windows 側の PowerShell が必要です。
WezTerm の開発・実機検証には **WezTerm nightly** を使用しています。

依存ツールはそれぞれの公式手順で導入してください。ccmux を Bun で実行する構成では
Bun も必要です。ポップアップの PATH から `python3`、`tmux`、`fzf`、`ccmux` が見える必要があります。

## 導入

WSL 内で実行します。

```sh
git clone https://github.com/datetaku/ccmux-jump.git
cd ccmux-jump
install -Dm755 ccmux_jump.py "$HOME/.local/bin/ccmux-jump"
```

Windows の `wezterm.exe` は PATH、`/mnt/c/Program Files/WezTerm/wezterm.exe`、
`/mnt/c/WezTerm/wezterm.exe` の順で探します。
別の場所なら、`~/.tmux.conf` のキー設定より前に **WSL 側の実行ファイルパス**を指定します。

```tmux
set-environment -g CCMUX_JUMP_WEZTERM '/mnt/c/Tools/WezTerm/wezterm.exe'
```

続いて `~/.tmux.conf` に追加します。`e` を使用済みなら別のキーを選んでください。

```tmux
bind-key e run-shell -C 'display-popup -EE -w 90% -h 80% "~/.local/bin/ccmux-jump --client-tty #{client_tty}"'
```

設定を反映します。WezTerm 側の再読み込みは不要です。

```sh
tmux source-file ~/.tmux.conf
```

更新時はリポジトリを pull して `install` を再実行します。
削除する場合は追加したキー設定と `~/.local/bin/ccmux-jump` を取り除き、tmux を再読み込みします。

### Windows Terminal の導入

キー設定は上と共通です。`~/.tmux.conf` に `set -s focus-events on` を追加して再読み込みし、開いている Windows Terminal の tmux クライアントを接続し直します。これで tmux がタブのフォーカス変更を受け取れます。端末の種類は一覧を開いた接続から自動判別します。

**Windows 側の PowerShell** で、ディストリビューション名、Linux ユーザー名、WSL 内のリポジトリの場所を合わせて実行します。この例では `ccmux` という名前の Windows Terminal ウィンドウで補助スクリプトが起動します。作業用の WSL タブもそのウィンドウで開きます。

```powershell
$distro = 'ArchLinux'
$user = 'your-linux-user'
$repo = '/home/your-linux-user/repos/ccmux-jump'
$src = "\\wsl.localhost\$distro" + $repo.Replace('/', '\') + '\windows-terminal.ps1'
$helper = Join-Path $env:LOCALAPPDATA 'ccmux-jump\windows-terminal.ps1'
New-Item -ItemType Directory -Force -Path (Split-Path $helper) | Out-Null
Copy-Item -LiteralPath $src -Destination $helper -ErrorAction Stop
$target = 'ccmux'
wt.exe -w $target new-tab powershell.exe -NoProfile -File $helper -Distro $distro -User $user -TargetWindow $target
```

すでに作業中のウィンドウを使う場合は、コマンドパレットの「ウィンドウを識別」で番号を確認します。そのウィンドウの PowerShell タブで `& $helper -Distro $distro -User $user -TargetWindow 3` の `3` を表示された番号に置き換えて実行します。開いているタブへの移動だけを使う場合は `-TargetWindow` を省略できます。

利用中は補助スクリプトのタブを開いておきます。登録したウィンドウの名前を変えた場合や開き直した場合は、現在の名前か番号でスクリプトを起動し直してください。更新時はファイルをコピーし直します。Windows から WSL に通信路を開き、Python・tmux・fzf・エージェント一覧は WSL 内で動かします。

## 操作

**tmux のプレフィックス → e** で開きます。プレフィックスが `Ctrl+Q` なら、
`Ctrl+Q` を押して離してから `e` を押します。この設定はプレフィックス自体を変更しません。

| 操作 | 動作 |
| --- | --- |
| 文字入力 | 一覧内の項目を検索 |
| 上下キー、Ctrl+K / Ctrl+J | エージェントを選択 |
| Enter | 対応するタブへ移動 |
| Ctrl+R | 即時更新 |
| Esc | 閉じる |

一覧の表示ラベルは英語です。`Question` は質問待ち、`Approval` は承認待ちを表します。
移動時にエラーがあればポップアップに表示を残します。Esc で閉じられます。

対象セッションに複数のタブが接続している場合、起動元が同じセッションなら起動元を優先し、
それ以外は直近に操作された tmux クライアントを選びます。

## 仕組みと制限

一覧を開いた tmux クライアントの `/proc/<pid>/environ` を読み、`TERM_PROGRAM=WezTerm` または Windows Terminal の `WT_SESSION` で端末を判別します。

**WezTerm** では、起動元の `WSL_INTEROP` を取得します。
その接続経由で Windows 側の `WEZTERM_PANE` を読み取り、WezTerm CLI の一覧と照合します。
対象の tmux window/pane を選択し、WezTerm CLI でタブを移動します。
移動元の接続先を変更する `switch-client` や `detach-client` は使いません。

**Windows Terminal** では、前面のウィンドウのタブを選び、どの tmux 接続がフォーカスを受け取ったかを照合します。初めて移動する際は、探している間ほかのタブが一瞬見えることがあります。次回からは記録したタブを先に確認し、並べ替え後も接続先を照合します。タブ名はそのままです。未接続のセッションに移動するには、`-TargetWindow` で登録したウィンドウで一覧を開きます。補助スクリプトがそのウィンドウに WSL タブを作成し、接続を確認してからペインを選択します。

- Windows の WezTerm または Windows Terminal から直接接続したローカル WSL の tmux を対象とします。Windows Terminal は同一の前面ウィンドウ内で、1タブにつき端末ペイン1つを使います。別ウィンドウにだけ接続済みの対象がある場合はエラーを表示します。
  Linux/macOS のネイティブ端末、SSH、入れ子の tmux、異なる WSL ディストリビューション間の移動は対象外です。
- ccmux と同じ tmux サーバーで使ってください。ペインIDはサーバーごとに異なります。
- 同じ tmux セッションを複数のタブで開いている場合、window/pane の選択は通常どおり共有されます。
- WezTerm と Windows Terminal の両方で、同じウィンドウ内のタブ移動を実機で確認しました。Windows Terminal と WSL の Arch Linux では、未接続のセッションを新しいタブで開き、2回目はそのタブを再利用できました。一覧から別タブのペインを選んだ後も、移動元の tmux 接続は維持されました。
- `unknown event: every` が出る場合は fzf を 0.73.0 以上へ更新してください。
- 一覧が空なら、まず `ccmux show --json` を確認してください。tmux ペインIDのある項目だけを表示します。
- タブ特定に失敗する場合は、WSL Interop が有効であることを確認し、WezTerm のタブから tmux に再接続してください。
- `cmd.exe` は PATH から探し、見つからなければ `/mnt/c/Windows/System32/cmd.exe` を使います。

エージェントの起動や worktree の作成は行いません。gtr など既存の運用をそのまま使えます。
Windows Terminal 用の補助スクリプトは、起動した PowerShell を開いている間だけ動作します。

## 開発

```sh
python3 -m unittest discover -s tests -v
python3 ccmux_jump.py --help
```

自動テストは外部コマンドをモック化し、Windows GUI なしの Linux で実行できます。
GitHub Actions は Python 3.10 / 3.14 を対象としています。
実機での確認方法は [docs/testing.md](docs/testing.md) を参照してください。

## ライセンス

[MIT](LICENSE)。ccmux、fzf、tmux、WezTerm、Windows Terminal はそれぞれ独立したライセンスで提供され、
このリポジトリには同梱しません。
