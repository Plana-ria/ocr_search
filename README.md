# 資料OCR・検索システム

このシステムは、PDFや画像資料を文字認識（OCR）して、ブラウザ上でキーワード検索できるようにするためのツールです。

基本的な流れはシンプルです。調べたいPDFや画像を`data/default/sources`に入れ、GUIを起動して「PDF/画像からOCR作成」タブで処理を実行します。処理が終わると、検索タブから資料内の言葉を検索でき、検索結果をクリックすると該当ページ画像とハイライトを確認できます。

一度処理した資料は、次回から差分だけ処理します。新しいPDFを追加した場合は追加分だけ、OCR結果だけを削除した場合は不足しているOCRだけを再作成します。必要な場合は、指定したファイルやフォルダだけを処理したり、既存結果を上書きして作り直したりすることもできます。

OCRには、国立国会図書館の研究開発部門「NDLラボ」が開発したOCRシステムを使用しています。古典籍・縦書き資料に向いた`NDL古典籍OCR-Lite`と、近現代の図書・雑誌資料向けの`NDLOCR-Lite`の2種類をGUI上で切り替えられます。PDFから画像への変換もPython内で行うため、別途PDF変換ソフトを入れる必要はありません。

## できること

- PDFや画像ファイルをデータセット単位で管理できます。
- PDFはPythonライブラリ`pypdfium2`を使ってページ画像へ変換できます。
- 画像化済みデータに対して`ndlkotenocr-lite`または`ndlocr-lite`のOCRを一括実行できます。
- OCR結果の`.txt`をキーワード検索し、CSV/TSV/JSONで保存できます。
- GUIで検索結果を開き、ページ画像上に該当OCR行をハイライト表示できます。
- GUIの「PDF/画像からOCR作成」タブから、`data/default/sources`に追加した新規PDF/画像を差分だけ画像化・OCRできます。

## ディレクトリ構成

```text
ocr_search/
  datasets.json              # データセット設定
  README.md
  src/
    config.py                # 設定読み込み
    prepare.py               # PDF/画像を検索用画像ディレクトリへ準備
    ocr_batch.py             # OCR一括実行
    search.py                # OCRテキスト検索CLI
    gui.py                   # ハイライト付き検索GUI
  ndlkotenocr-lite/          # Gitサブモジュール
  ndlocr-lite/               # Gitサブモジュール
```

## 環境構築

サブモジュールとPython仮想環境を使って、OCR部分も含めて一括で準備します。

```bash
git clone <このリポジトリのURL> ocr_search
cd ocr_search
git submodule update --init --recursive
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Windows PowerShellの場合は、仮想環境の有効化だけ次のようにします。

```bash
cd ocr_search
git submodule update --init --recursive
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

環境構築後、GUIを起動します。

```bash
python -m src.gui --dataset default
```

起動すると既定ブラウザで自動的に次のURLを開きます。

```text
http://127.0.0.1:8770
```

ブラウザを自動起動したくない場合は、`--no-browser`を付けます。

```bash
python -m src.gui --dataset default --no-browser
```

サンプルデータで試す場合は、`sample`データセットを指定します。

```bash
python -m src.gui --dataset sample
```

サンプルデータは`data/sample/sources`に入っています。

## 新しいPDF・画像データを追加する

`ocr_search/data/default/sources`にPDFや画像を置きます。

```text
ocr_search/data/default/sources/
  資料カテゴリ/
    資料名.pdf
```

PDFと画像ファイルは分類せず、同じ`sources`内に混在して置けます。画像ファイルは`images`へ相対パスを保ったままコピーされます。

```text
ocr_search/data/default/sources/
  資料名.pdf
  page-001.jpg
  写真資料/
    page-002.jpg
```

CLIで画像準備からOCRまで実行する場合は、次の順に実行します。PDF変換には`pypdfium2`を使います。

```bash
python -m src.prepare --dataset default
```

OCRを実行します。

```bash
python -m src.ocr_batch --dataset default --device cpu --ocr-engine ndlkotenocr-lite
```

検索します。

```bash
python -m src.search --dataset default --ocr-engine ndlkotenocr-lite キーワード
```

GUIの「PDF/画像からOCR作成」タブでは、`NDL古典籍OCR-Lite`または`NDLOCR-Lite`を選んで「差分だけ自動処理する」を押せます。処理は次の順に進みます。

- `data/default/sources`にあるPDF/画像を確認します。
- PDFのページ画像や画像コピーが`data/default/images`に不足している場合だけ補完します。
- 画像ファイルは変換せず、そのまま`data/default/images`へコピーします。
- 選択したOCRエンジン用の出力先にOCR結果が不足している画像だけOCRします。
- 画像だけ削除された場合は画像だけ再生成し、OCRだけ削除された場合はOCRだけ再実行します。

対象ファイル/ディレクトリを指定すると、その範囲だけ処理できます。空欄なら全体を処理します。

```text
資料名.pdf
写真資料
写真資料/page-001.jpg
```

Windows環境では`\`区切りでも指定できます。

```text
写真資料\page-001.jpg
```

「差分以外も上書き処理する」にチェックを入れると、既存の画像やOCR結果があっても指定範囲を再生成・再OCRします。

OCR結果は混在を避けるため、エンジン別に保存されます。検索タブでもOCRエンジンを選択できます。

```text
data/default/ocr/ndlkotenocr-lite/
data/default/ocr/ndlocr-lite/
```

## データセット設定

`datasets.json`にデータセットを追加すると、複数の資料群を切り替えられます。

```json
{
  "datasets": {
    "my_dataset": {
      "root": "./data/my_dataset",
      "source_root": "sources",
      "image_root": "images",
      "ocr_root": "ocr",
      "results_root": "./outputs/search_results",
      "ocr_engine": "ndlkotenocr-lite",
      "ndlkotenocr_root": "../../ndlkotenocr-lite",
      "ndlocr_root": "../../ndlocr-lite"
    }
  }
}
```

各パスの意味は次の通りです。

- `source_root`: 元PDF・元画像を置く場所です。
- `image_root`: OCRにかけるページ画像の保存先です。
- `ocr_root`: OCR結果の`.txt`、`.json`、`.xml`の保存先です。
- `results_root`: 検索結果CSV/TSV/JSONの保存先です。
- `ocr_engine`: 既定で使うOCRエンジンです。`ndlkotenocr-lite`または`ndlocr-lite`を指定できます。
- `ndlkotenocr_root`: `ndlkotenocr-lite`サブモジュールの場所です。
- `ndlocr_root`: `ndlocr-lite`サブモジュールの場所です。

## 注意

- `.venv`はGit管理外です。環境を作り直す場合は`.venv`を削除して、環境構築手順を再実行してください。
- OCRエンジンはサブモジュール化した`ndlkotenocr-lite`または`ndlocr-lite`を利用します。
- GUIのハイライトは、OCR結果の`.json`に`boundingBox`が含まれている場合に表示されます。
