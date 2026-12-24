from __future__ import annotations

import argparse
import html
import json
import mimetypes
import os
import shutil
import sys
import threading
import webbrowser
from dataclasses import dataclass
from email.parser import BytesParser
from email.policy import default
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from . import search
from .automation import AutomationRunner, source_files
from .config import DEFAULT_CONFIG, DatasetConfig, load_config
from .index_progress import IndexProgress
from .index_session import index_session
from .prepare import is_pdf_file


@dataclass(frozen=True)
class DisplayHit:
    source_path: str
    page: int | None
    keywords: tuple[str, ...]
    excerpt: str
    ocr_rel: str
    score: float | None = None
    line_ids: tuple[int, ...] = ()


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


@dataclass(frozen=True)
class UploadedFile:
    filename: str
    content: bytes


HTML_PAGE = """<!doctype html>
<html lang="ja">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>資料OCR・検索システム</title>
  <style>
    :root {
      --bg: #f6f1e9;
      --panel: rgba(255, 252, 247, 0.96);
      --ink: #302820;
      --muted: #77695d;
      --line: #decfc0;
      --accent: #925334;
      --accent-soft: #f1cdaa;
      --marker: rgba(234, 96, 96, 0.28);
      --shadow: 0 20px 42px rgba(93, 67, 47, 0.12);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: "Hiragino Sans", "Yu Gothic", sans-serif;
      color: var(--ink);
      min-height: 100vh;
      background:
        radial-gradient(circle at top left, rgba(241, 205, 170, 0.32), transparent 26%),
        radial-gradient(circle at 86% 12%, rgba(146, 83, 52, 0.13), transparent 24%),
        linear-gradient(180deg, #fffdf9 0%, var(--bg) 100%);
    }
    .shell { width: min(1360px, calc(100% - 24px)); margin: 18px auto 28px; }
    .hero {
      border-radius: 24px;
      background: linear-gradient(135deg, rgba(146, 83, 52, 0.96), rgba(83, 58, 43, 0.94));
      color: #fff9f3;
      padding: 24px 26px;
      box-shadow: var(--shadow);
    }
    .hero-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap; }
    .hero h1 { margin: 0 0 8px; font-size: clamp(28px, 4vw, 40px); }
    .hero p { margin: 0; max-width: 880px; line-height: 1.7; color: rgba(255, 246, 236, 0.92); }
    .dataset-badge {
      min-width: min(100%, 280px);
      border: 1px solid rgba(255, 249, 243, 0.26);
      border-radius: 18px;
      padding: 12px 14px;
      background: rgba(255, 249, 243, 0.12);
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.12);
    }
    .dataset-badge span {
      display: block;
      color: rgba(255, 246, 236, 0.72);
      font-size: 12px;
      font-weight: 800;
      letter-spacing: 0.08em;
    }
    .dataset-badge strong { display: block; margin-top: 4px; font-size: 19px; color: #fffdfa; }
    .dataset-badge code {
      display: block;
      margin-top: 6px;
      color: rgba(255, 246, 236, 0.84);
      font-size: 12px;
      word-break: break-all;
    }
    .panel {
      margin-top: 18px;
      background: var(--panel);
      border: 1px solid rgba(222, 207, 192, 0.9);
      border-radius: 22px;
      padding: 20px;
      box-shadow: var(--shadow);
    }
    .tabs {
      display: inline-flex;
      flex-wrap: wrap;
      align-items: flex-end;
      gap: 0;
      margin: 0 0 -1px;
      padding: 6px 6px 0;
      border: 1px solid rgba(222, 207, 192, 0.9);
      border-bottom: 0;
      border-radius: 18px 18px 0 0;
      background: linear-gradient(180deg, rgba(244, 231, 219, 0.92), rgba(244, 231, 219, 0.45));
    }
    .tab-button {
      position: relative;
      min-width: 150px;
      border: 1px solid transparent;
      border-bottom: 0;
      border-radius: 14px 14px 0 0;
      padding: 13px 20px 14px;
      background: transparent;
      color: var(--muted);
      font-size: 15px;
      transform: none;
    }
    .tab-button:hover { transform: none; background: rgba(255, 253, 250, 0.62); color: var(--accent); }
    .tab-button.active {
      margin-bottom: -1px;
      border-color: rgba(222, 207, 192, 0.95);
      background: #fffdfa;
      color: var(--accent);
      box-shadow: 0 -8px 18px rgba(93, 67, 47, 0.08);
    }
    .tab-button.active::after {
      content: "";
      position: absolute;
      left: 18px;
      right: 18px;
      bottom: 7px;
      height: 3px;
      border-radius: 999px;
      background: var(--accent);
    }
    .tab-pane {
      display: none;
      border: 1px solid rgba(222, 207, 192, 0.9);
      border-radius: 0 18px 18px;
      background: rgba(255, 253, 250, 0.62);
      padding: 18px;
    }
    .tab-pane.active { display: block; }
    .controls { display: grid; grid-template-columns: 1.6fr 160px 160px; gap: 12px; align-items: end; }
    .controls.search-controls { grid-template-columns: 180px minmax(0, 1fr); }
    .controls.search-settings { grid-template-columns: 180px 130px 130px 180px; margin-top: 12px; }
    .search-controls > div, .search-settings > div { min-width: 0; }
    .process-controls { display: grid; grid-template-columns: 180px 180px 180px 220px 1fr; gap: 12px; align-items: end; }
    .process-target { display: grid; grid-template-columns: 1fr 220px; gap: 12px; align-items: end; margin-top: 12px; }
    .process-target-main { display: grid; gap: 10px; }
    .picker-row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
    .picker-note { color: var(--muted); font-size: 13px; line-height: 1.5; }
    label { display: block; font-size: 13px; font-weight: 700; color: var(--muted); margin-bottom: 8px; }
    input[type="text"], input[type="number"], select {
      width: 100%;
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 13px 15px;
      font-size: 16px;
      background: #fffdfa;
      color: var(--ink);
    }
    .process-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-top: 16px; }
    .metric { border: 1px solid #eadbcd; border-radius: 16px; padding: 14px; background: #fffdfa; }
    .metric strong { display: block; font-size: 24px; margin-top: 4px; color: var(--accent); }
    .log-box {
      margin-top: 16px;
      border: 1px solid #eadbcd;
      border-radius: 16px;
      background: #2f261f;
      color: #fff3e8;
      padding: 14px;
      min-height: 260px;
      max-height: 52vh;
      overflow: auto;
      white-space: pre-wrap;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 13px;
      line-height: 1.55;
    }
    .options, .button-row, .summary { display: flex; flex-wrap: wrap; gap: 10px 16px; align-items: center; }
    .options { margin-top: 12px; }
    .button-row { margin-top: 16px; }
    .summary { margin-top: 10px; color: var(--muted); font-size: 14px; }
    .checkbox { display: inline-flex; align-items: center; gap: 8px; color: var(--muted); font-size: 14px; }
    button {
      border: 0;
      border-radius: 999px;
      padding: 12px 18px;
      font-size: 14px;
      font-weight: 700;
      cursor: pointer;
      transition: transform 0.15s ease, opacity 0.15s ease;
    }
    button:hover { transform: translateY(-1px); }
    button:disabled { opacity: 0.55; cursor: wait; transform: none; }
    .primary { background: var(--accent); color: white; }
    .secondary { background: var(--accent-soft); color: var(--accent); }
    .status { margin-top: 12px; min-height: 22px; color: var(--muted); font-size: 14px; }
    .results { margin-top: 18px; border: 1px solid rgba(222, 207, 192, 0.9); border-radius: 18px; background: #fffdfa; overflow: hidden; }
    .section-head { padding: 14px 16px; background: #f4e7db; color: #6b4a38; font-size: 13px; font-weight: 800; letter-spacing: 0.06em; text-transform: uppercase; }
    .table-wrap { overflow: auto; max-height: 70vh; }
    table { width: 100%; border-collapse: collapse; }
    th, td { padding: 13px 14px; font-size: 14px; text-align: left; vertical-align: top; border-bottom: 1px solid #efe4da; line-height: 1.55; }
    thead th { position: sticky; top: 0; background: #fbf4ee; color: #775546; font-size: 12px; letter-spacing: 0.06em; text-transform: uppercase; }
    tbody tr { cursor: pointer; transition: background 0.12s ease; }
    tbody tr:hover, tbody tr.active { background: rgba(241, 205, 170, 0.38); }
    .empty { padding: 28px; color: var(--muted); text-align: center; }
    .modal { position: fixed; inset: 0; display: none; align-items: center; justify-content: center; padding: 24px; background: rgba(38, 28, 21, 0.62); z-index: 999; backdrop-filter: blur(4px); }
    .modal.open { display: flex; }
    .modal-card { width: min(1380px, 100%); max-height: min(94vh, 1100px); overflow: auto; border-radius: 22px; background: #fffdfa; border: 1px solid rgba(222, 207, 192, 0.9); box-shadow: 0 24px 60px rgba(27, 20, 14, 0.28); }
    .modal-head { position: sticky; top: 0; z-index: 2; display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 14px 16px; background: #f4e7db; border-bottom: 1px solid #eadbcd; }
    .close-button { width: 40px; height: 40px; border-radius: 999px; padding: 0; font-size: 22px; background: rgba(255, 248, 243, 0.95); color: var(--accent); border: 1px solid rgba(222, 207, 192, 0.9); }
    .viewer-info-bar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 14px 14px 6px;
    }
    .viewer-meta { flex: 1 1 auto; min-width: 0; color: var(--muted); font-size: 14px; line-height: 1.6; }
    .viewer-stage { padding: 4px 14px 16px; }
    .viewer-layout { display: grid; grid-template-columns: minmax(0, 1fr) 220px; gap: 14px; align-items: start; }
    .viewer-panel { display: grid; grid-template-rows: 1fr auto; gap: 8px; }
    .viewer-middle { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: 10px; align-items: center; }
    .viewer-top-controls {
      display: grid;
      grid-template-columns: 120px minmax(0, 1fr) 120px auto;
      align-items: center;
      gap: 10px;
      flex: 0 0 auto;
    }
    .viewer-top-nav {
      display: flex;
      justify-content: center;
      grid-column: 2;
    }
    .viewer-zoom-wrap { display: flex; justify-content: flex-end; grid-column: 4; }
    .viewer-bottom-nav { display: flex; justify-content: center; }
    .viewer-zoom {
      display: flex;
      justify-content: center;
      align-items: center;
      gap: 10px;
      padding: 6px 10px;
      border: 1px solid rgba(234, 219, 205, 0.96);
      border-radius: 999px;
      background: rgba(255, 250, 245, 0.96);
      box-shadow: 0 10px 24px rgba(70, 48, 32, 0.08);
    }
    .zoom-button {
      width: 38px;
      height: 38px;
      min-width: 38px;
      border-radius: 999px;
      padding: 0;
      font-size: 22px;
      line-height: 1;
    }
    .zoom-slider {
      width: min(240px, 38vw);
      accent-color: var(--accent);
    }
    .zoom-value {
      min-width: 54px;
      text-align: right;
      color: var(--accent);
      font-size: 13px;
      font-weight: 800;
    }
    .image-shell {
      position: relative;
      display: flex;
      justify-content: center;
      align-items: flex-start;
      width: 100%;
      height: min(72vh, 820px);
      border-radius: 16px;
      overflow: auto;
      border: 1px solid #eadbcd;
      background: #f8f3ee;
      min-height: 520px;
      padding: 10px;
    }
    .image-zoom-layer { position: relative; width: 100%; flex: 0 0 auto; }
    .image-shell img { display: block; width: 100%; height: auto; }
    .image-shell svg { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
    .nav-button {
      min-width: 128px;
      min-height: 52px;
      border-radius: 999px;
      border: 1px solid rgba(222, 207, 192, 0.95);
      background: rgba(255, 250, 245, 0.94);
      color: var(--accent);
      font-weight: 800;
      padding: 10px 14px;
      box-shadow: 0 14px 30px rgba(70, 48, 32, 0.14);
      pointer-events: auto;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      line-height: 1;
    }
    .nav-button:hover { transform: translateY(-1px); }
    .nav-button:disabled { opacity: 0.4; cursor: not-allowed; transform: none; }
    .nav-arrow { display: inline-block; font-size: 22px; line-height: 1; flex: 0 0 auto; }
    .nav-label { display: inline-block; font-size: 13px; line-height: 1.2; letter-spacing: 0.02em; white-space: nowrap; }
    .nav-up, .nav-down { flex-direction: column; gap: 4px; min-width: 124px; min-height: 64px; }
    .nav-up .nav-arrow, .nav-down .nav-arrow { font-size: 21px; }
    .nav-up .nav-label, .nav-down .nav-label { font-size: 12px; text-align: center; }
    .nav-left, .nav-right { flex-direction: column; gap: 4px; min-width: 120px; min-height: 74px; }
    .nav-left .nav-arrow, .nav-right .nav-arrow { font-size: 21px; }
    .nav-left .nav-label, .nav-right .nav-label { text-align: center; }
    .viewer-help { margin-top: 6px; font-size: 12px; color: var(--muted); text-align: center; }
    #lineList { max-height: 72vh; overflow: auto; }
    .line-item { padding: 10px 12px; border-radius: 12px; background: rgba(248, 240, 231, 0.85); margin-top: 8px; line-height: 1.55; font-size: 14px; }
    .line-tags { color: var(--accent); font-size: 12px; font-weight: 700; margin-bottom: 4px; }
    .keyword-hit {
      border-radius: 5px;
      padding: 1px 3px;
      background: rgba(190, 34, 34, 0.18);
      color: #a51f1f;
      font-weight: 800;
    }
    @media (max-width: 600px) {
      .controls.search-controls { grid-template-columns: minmax(0, 1fr); }
      .search-controls #searchMode { width: min(180px, 100%); }
      .controls.search-settings { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
    @media (max-width: 980px) {
      .controls, .process-controls, .process-target, .process-grid, .viewer-layout { grid-template-columns: 1fr; }
      .shell { width: min(100% - 16px, 1360px); }
      .hero, .panel { border-radius: 18px; }
      .modal { padding: 10px; }
      .viewer-info-bar { flex-direction: column; align-items: stretch; }
      .viewer-top-controls { grid-template-columns: 1fr; }
      .viewer-top-nav, .viewer-zoom-wrap { grid-column: auto; justify-content: center; }
      .viewer-middle { grid-template-columns: 1fr; }
      .viewer-side-nav { display: flex; justify-content: center; }
      .viewer-zoom { flex-wrap: wrap; border-radius: 18px; }
      .zoom-slider { width: min(220px, 100%); }
      .image-shell { height: min(60vh, 560px); min-height: 0; }
      .nav-button { min-width: 120px; }
      .nav-left, .nav-right { min-width: 120px; min-height: 70px; }
      #lineList { max-height: none; }
    }
  </style>
</head>
<body>
  <main class="shell">
    <section class="hero">
      <div class="hero-top">
        <div>
          <h1>資料OCR・検索システム</h1>
          <p>PDF・画像データセットを検索し、検索結果のページ画像にOCR行のハイライトを重ねて表示します。</p>
        </div>
        <div class="dataset-badge">
          <span>現在のデータセット</span>
          <strong>__DATASET_NAME__</strong>
          <code>__DATASET_ROOT__</code>
        </div>
      </div>
    </section>
    <section class="panel">
      <div class="tabs" role="tablist" aria-label="機能切替">
        <button class="tab-button active" type="button" role="tab" aria-selected="true" aria-controls="searchTab" data-tab="searchTab">検索</button>
        <button class="tab-button" type="button" role="tab" aria-selected="false" aria-controls="processTab" data-tab="processTab">PDF/画像からOCR作成</button>
      </div>

      <div id="searchTab" class="tab-pane active" role="tabpanel">
        <div class="controls search-controls">
          <div><label for="searchMode">検索方法</label><select id="searchMode"><option value="keyword">キーワード検索</option><option value="semantic">意味検索（ベクトル）</option></select></div>
          <div><label for="keywords">検索語・文章</label><input id="keywords" type="text" placeholder="例: 羅生門, 下人"></div>
        </div>
        <div class="controls search-settings">
          <div><label for="searchOcrEngine">OCRエンジン</label><select id="searchOcrEngine"><option value="ndlkotenocr-lite">NDL古典籍OCR-Lite</option><option value="ndlocr-lite">NDLOCR-Lite</option></select></div>
          <div><label for="contextChars">前後の文字数</label><input id="contextChars" type="number" min="0" value="40"></div>
          <div id="chunkingSetting" hidden><label for="chunking">チャンキング</label><select id="chunking"><option value="layout">版面・文単位</option><option value="fixed">固定長（360文字）</option></select></div>
          <div><label for="maxResults">最大表示件数</label><input id="maxResults" type="number" min="1" value="300"></div>
        </div>
        <div class="options"><span>意味検索は初回にモデルを取得し、OCR の索引を作成します。類似度順に表示します。</span></div>
        <div class="options"><label class="checkbox"><input id="ignoreCase" type="checkbox"> 大文字小文字を無視</label></div>
        <div class="button-row">
          <button id="searchButton" class="primary" type="button">検索する</button>
          <button id="downloadCsv" class="secondary" type="button" hidden>CSV保存</button>
          <button id="downloadTsv" class="secondary" type="button" hidden>TSV保存</button>
          <button id="downloadJson" class="secondary" type="button" hidden>JSON保存</button>
        </div>
        <div class="status" id="status">キーワードを入力して検索できます。</div>
        <div id="indexProgress" hidden>
          <progress id="indexProgressBar" style="width:min(500px, 100%)" aria-label="索引作成の進捗"></progress>
          <span id="indexProgressText"></span>
        </div>
        <div class="summary" id="summary"></div>
        <section class="results">
          <div class="section-head">Search Results</div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>ID</th><th>Source</th><th>Page</th><th>Keywords / Score</th><th>Excerpt</th></tr></thead>
              <tbody id="resultsBody"><tr><td class="empty" colspan="5">まだ検索結果はありません。</td></tr></tbody>
            </table>
          </div>
        </section>
      </div>

      <div id="processTab" class="tab-pane" role="tabpanel">
        <div class="process-controls">
          <div><label for="processDpi">PDF画像化DPI</label><input id="processDpi" type="number" min="72" value="300"></div>
          <div><label for="processFormat">画像形式</label><select id="processFormat"><option value="jpg">jpg</option><option value="png">png</option></select></div>
          <div><label for="processDevice">OCR device</label><select id="processDevice"><option value="cpu">cpu</option><option value="cuda">cuda</option></select></div>
          <div><label for="processOcrEngine">OCRエンジン</label><select id="processOcrEngine"><option value="ndlkotenocr-lite">NDL古典籍OCR-Lite</option><option value="ndlocr-lite">NDLOCR-Lite</option></select></div>
          <div><button id="processButton" class="primary" type="button">差分だけ自動処理する</button></div>
        </div>
        <div class="process-target">
          <div class="process-target-main">
            <div>
              <label for="processTargetPath">対象ファイル/ディレクトリ (空欄なら全体)</label>
              <input id="processTargetPath" type="text" placeholder="例: 資料名.pdf / 写真資料 / /Users/name/Documents/file.pdf">
            </div>
            <div class="picker-row">
              <button id="processPickFiles" class="secondary" type="button">ファイル選択</button>
              <button id="processPickFolder" class="secondary" type="button">フォルダ選択</button>
              <input id="processFileInput" type="file" accept=".pdf,image/*" multiple hidden>
              <input id="processFolderInput" type="file" webkitdirectory directory multiple hidden>
            </div>
            <div class="picker-note" id="processSelectionNote">直接入力でも、Finder / エクスプローラーでの選択でも指定できます。`sources`外の指定は`sources`直下へコピーしてから処理します。</div>
          </div>
          <label class="checkbox"><input id="processForce" type="checkbox"> 差分以外も上書き処理する</label>
        </div>
        <div class="status" id="processStatus">`data/default/sources`にPDFや画像を置いてから実行してください。対象パスは`sources`からの相対パスで指定できます。</div>
        <div class="process-grid">
          <div class="metric">画像生成<strong id="metricImageCreated">0</strong></div>
          <div class="metric">画像スキップ<strong id="metricImageSkipped">0</strong></div>
          <div class="metric">OCR実行<strong id="metricOcrCreated">0</strong></div>
          <div class="metric">OCRスキップ<strong id="metricOcrSkipped">0</strong></div>
          <div class="metric">画像失敗<strong id="metricImageFailed">0</strong></div>
          <div class="metric">OCR失敗<strong id="metricOcrFailed">0</strong></div>
        </div>
        <div id="processLog" class="log-box">まだ処理ログはありません。</div>
      </div>
    </section>
  </main>
  <div class="modal" id="viewerModal" aria-hidden="true">
    <div class="modal-card">
      <div class="modal-head"><strong>Page Viewer</strong><button id="closeModal" class="close-button" type="button" aria-label="閉じる">×</button></div>
      <div class="viewer-info-bar">
        <div class="viewer-meta" id="viewerMeta">検索結果をクリックすると、ここにページ画像とハイライトが表示されます。</div>
        <div class="viewer-top-controls">
          <div class="viewer-top-nav">
            <button id="navPagePrev" class="nav-button nav-up" type="button" aria-label="前ページ">
              <span class="nav-arrow" aria-hidden="true">↑</span><span class="nav-label">前ページ</span>
            </button>
          </div>
          <div class="viewer-zoom-wrap">
            <div class="viewer-zoom">
              <button id="zoomOut" class="secondary zoom-button" type="button" aria-label="縮小">-</button>
              <input id="zoomSlider" class="zoom-slider" type="range" min="5" max="300" step="5" value="100" aria-label="画像拡大率">
              <button id="zoomIn" class="secondary zoom-button" type="button" aria-label="拡大">+</button>
              <div id="zoomValue" class="zoom-value">100%</div>
            </div>
          </div>
        </div>
      </div>
      <div class="viewer-stage">
        <div class="viewer-layout">
          <div class="viewer-panel">
            <div class="viewer-middle">
              <div class="viewer-side-nav">
                <button id="navResultPrev" class="nav-button nav-left" type="button" aria-label="前の検索結果">
                  <span class="nav-arrow" aria-hidden="true">←</span><span class="nav-label">前の検索結果</span>
                </button>
              </div>
              <div class="image-shell">
                <div id="imageZoomLayer" class="image-zoom-layer">
                  <img id="pageImage" alt="" hidden>
                  <svg id="overlay" hidden></svg>
                </div>
              </div>
              <div class="viewer-side-nav">
                <button id="navResultNext" class="nav-button nav-right" type="button" aria-label="次の検索結果">
                  <span class="nav-arrow" aria-hidden="true">→</span><span class="nav-label">次の検索結果</span>
                </button>
              </div>
            </div>
            <div class="viewer-bottom-nav">
                <button id="navPageNext" class="nav-button nav-down" type="button" aria-label="次ページ">
                  <span class="nav-label">次ページ</span><span class="nav-arrow" aria-hidden="true">↓</span>
                </button>
            </div>
            <div class="viewer-help">↑↓で同じ資料の前後ページ、←→で検索結果の前後へ移動できます。</div>
          </div>
          <div id="lineList"></div>
        </div>
      </div>
    </div>
  </div>
  <script>
    const elements = {
      chunking: document.getElementById("chunking"), chunkingSetting: document.getElementById("chunkingSetting"),
      keywords: document.getElementById("keywords"), searchMode: document.getElementById("searchMode"), contextChars: document.getElementById("contextChars"),
      maxResults: document.getElementById("maxResults"), ignoreCase: document.getElementById("ignoreCase"), searchOcrEngine: document.getElementById("searchOcrEngine"),
      indexProgress: document.getElementById("indexProgress"), indexProgressBar: document.getElementById("indexProgressBar"),
      indexProgressText: document.getElementById("indexProgressText"),
      searchButton: document.getElementById("searchButton"), status: document.getElementById("status"),
      summary: document.getElementById("summary"), resultsBody: document.getElementById("resultsBody"),
      downloadCsv: document.getElementById("downloadCsv"), downloadTsv: document.getElementById("downloadTsv"),
      downloadJson: document.getElementById("downloadJson"), viewerModal: document.getElementById("viewerModal"),
      closeModal: document.getElementById("closeModal"), viewerMeta: document.getElementById("viewerMeta"),
      pageImage: document.getElementById("pageImage"), overlay: document.getElementById("overlay"), lineList: document.getElementById("lineList"),
      imageShell: document.getElementById("imageZoomLayer"), zoomOut: document.getElementById("zoomOut"),
      zoomIn: document.getElementById("zoomIn"), zoomSlider: document.getElementById("zoomSlider"), zoomValue: document.getElementById("zoomValue"),
      navPagePrev: document.getElementById("navPagePrev"), navPageNext: document.getElementById("navPageNext"),
      navResultPrev: document.getElementById("navResultPrev"), navResultNext: document.getElementById("navResultNext"),
      processButton: document.getElementById("processButton"), processStatus: document.getElementById("processStatus"),
      processDpi: document.getElementById("processDpi"), processFormat: document.getElementById("processFormat"), processDevice: document.getElementById("processDevice"),
      processOcrEngine: document.getElementById("processOcrEngine"), processTargetPath: document.getElementById("processTargetPath"),
      processPickFiles: document.getElementById("processPickFiles"), processPickFolder: document.getElementById("processPickFolder"),
      processFileInput: document.getElementById("processFileInput"), processFolderInput: document.getElementById("processFolderInput"),
      processSelectionNote: document.getElementById("processSelectionNote"),
      processForce: document.getElementById("processForce"),
      processLog: document.getElementById("processLog"), metricImageCreated: document.getElementById("metricImageCreated"),
      metricImageSkipped: document.getElementById("metricImageSkipped"), metricOcrCreated: document.getElementById("metricOcrCreated"),
      metricOcrSkipped: document.getElementById("metricOcrSkipped"), metricImageFailed: document.getElementById("metricImageFailed"),
      metricOcrFailed: document.getElementById("metricOcrFailed"),
    };
    let lastQuery = null; let currentRows = []; let selectedUploads = [];
    let currentResultIndex = -1; let currentViewer = null;
    let currentZoom = 100;
    function setStatus(text) { elements.status.textContent = text; }
    function escapeHtml(text) { return String(text).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;"); }
    function escapeRegExp(text) { return String(text).replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&"); }
    function clampZoom(value) { return Math.min(300, Math.max(5, Number(value) || 100)); }
    function applyZoom(value) {
      currentZoom = clampZoom(value);
      elements.imageShell.style.width = `${currentZoom}%`;
      elements.zoomSlider.value = String(currentZoom);
      elements.zoomValue.textContent = `${currentZoom}%`;
    }
    function highlightKeywords(text, keywords, ignoreCase) {
      const source = String(text);
      const terms = [...new Set((keywords || []).filter(Boolean))].sort((a, b) => b.length - a.length);
      if (!terms.length) return escapeHtml(source);
      const pattern = new RegExp(terms.map(escapeRegExp).join("|"), ignoreCase ? "giu" : "gu");
      let html = ""; let lastIndex = 0;
      source.replace(pattern, (match, offset) => {
        html += escapeHtml(source.slice(lastIndex, offset));
        html += `<span class="keyword-hit">${escapeHtml(match)}</span>`;
        lastIndex = offset + match.length;
        return match;
      });
      return html + escapeHtml(source.slice(lastIndex));
    }
    function buildQuery(format = "json") {
      const params = new URLSearchParams();
      params.set("chunking", elements.chunking.value); params.set("mode", elements.searchMode.value); params.set("keywords", elements.keywords.value); params.set("context_chars", elements.contextChars.value || "40");
      params.set("max_results", elements.maxResults.value || "300"); params.set("ignore_case", elements.ignoreCase.checked ? "1" : "0");
      params.set("ocr_engine", elements.searchOcrEngine.value);
      params.set("format", format); return params;
    }
    function updateDownloadButtons() {
      for (const button of [elements.downloadCsv, elements.downloadTsv, elements.downloadJson]) {
        button.hidden = !lastQuery; button.disabled = !lastQuery;
      }
    }
    function clearViewer(message) {
      elements.viewerMeta.textContent = message; elements.pageImage.hidden = true; elements.overlay.hidden = true;
      elements.overlay.innerHTML = ""; elements.pageImage.removeAttribute("src"); elements.lineList.innerHTML = "";
      currentViewer = null; updateViewerNav();
    }
    function updateActiveRow() {
      for (const tr of elements.resultsBody.querySelectorAll("tr[data-index]")) tr.classList.toggle("active", Number(tr.dataset.index) === currentResultIndex);
    }
    function updateViewerNav() {
      elements.navResultPrev.disabled = currentResultIndex <= 0;
      elements.navResultNext.disabled = currentResultIndex < 0 || currentResultIndex >= currentRows.length - 1;
      elements.navPagePrev.disabled = !currentViewer?.prev_page_ocr_rel;
      elements.navPageNext.disabled = !currentViewer?.next_page_ocr_rel;
    }
    function renderRows(rows) {
      currentRows = rows;
      currentResultIndex = -1;
      if (!rows.length) {
        elements.resultsBody.innerHTML = '<tr><td class="empty" colspan="5">一致する結果は見つかりませんでした。</td></tr>';
        updateViewerNav();
        return;
      }
      elements.resultsBody.innerHTML = rows.map((row, index) => `<tr data-index="${index}"><td>${escapeHtml(row.id)}</td><td>${escapeHtml(row.source_path)}</td><td>${row.page ?? ""}</td><td>${escapeHtml(row.score == null ? row.keywords.join(", ") : Number(row.score).toFixed(4))}</td><td>${escapeHtml(row.excerpt || "")}</td></tr>`).join("");
      for (const tr of elements.resultsBody.querySelectorAll("tr[data-index]")) tr.addEventListener("click", () => openResult(Number(tr.dataset.index)));
      updateActiveRow(); updateViewerNav();
    }
    function renderOverlay(data) {
      elements.viewerMeta.innerHTML = `<div><strong>${escapeHtml(data.source_path)}</strong></div><div>ページ: ${data.page ?? ""} / OCR: ${escapeHtml(data.ocr_rel)}</div><div>ヒット行数: ${data.boxes.length}</div>`;
      elements.pageImage.src = `${data.image_url}&_ts=${Date.now()}`; elements.pageImage.hidden = false; elements.overlay.hidden = false;
      elements.overlay.setAttribute("viewBox", `0 0 ${data.image_width} ${data.image_height}`);
      elements.overlay.innerHTML = data.boxes.map((box) => `<rect x="${box.x}" y="${box.y}" width="${box.width}" height="${box.height}" fill="rgba(234,96,96,0.28)" rx="8" ry="8"></rect>`).join("");
      elements.lineList.innerHTML = data.boxes.length ? data.boxes.map((box) => `<div class="line-item"><div class="line-tags">${escapeHtml(box.keywords.join(", ") || "検索チャンク")}</div><div>${highlightKeywords(box.text, box.keywords, elements.ignoreCase.checked)}</div></div>`).join("") : '<div class="line-item">対応するOCR行座標がないため、画像上のマーカーは表示していません。</div>';
      currentViewer = data; updateActiveRow(); updateViewerNav();
    }
    async function loadViewer(ocrRel, keywords, lineIds = []) {
      clearViewer("ページ画像を読み込んでいます..."); setStatus("ページ画像を読み込んでいます...");
      const params = new URLSearchParams(); params.set("ocr_rel", ocrRel); params.set("keywords", (keywords || []).join(",")); params.set("ignore_case", elements.ignoreCase.checked ? "1" : "0");
      params.set("ocr_engine", lastQuery?.get("ocr_engine") || elements.searchOcrEngine.value);
      params.set("line_ids", lineIds.join(","));
      try {
        const response = await fetch(`/api/page_detail?${params.toString()}`); const data = await response.json();
        if (!response.ok) throw new Error(data.error || "ページ情報の取得に失敗しました。");
        renderOverlay(data); elements.viewerModal.classList.add("open"); setStatus("ページ画像を表示しました。");
      } catch (error) { clearViewer(error.message || "ページ情報の取得に失敗しました。"); setStatus(error.message || "ページ情報の取得に失敗しました。"); }
    }
    async function openResult(index) {
      const row = currentRows[index]; if (!row) return;
      currentResultIndex = index; updateActiveRow(); updateViewerNav();
      await loadViewer(row.ocr_rel, row.keywords, row.line_ids || []);
    }
    async function openAdjacentPage(direction) {
      const target = direction < 0 ? currentViewer?.prev_page_ocr_rel : currentViewer?.next_page_ocr_rel;
      if (!target) return;
      const row = currentRows[currentResultIndex];
      await loadViewer(target, row?.keywords || []);
    }
    async function openAdjacentResult(direction) {
      const nextIndex = currentResultIndex + direction;
      if (nextIndex < 0 || nextIndex >= currentRows.length) return;
      await openResult(nextIndex);
    }
    function watchIndexProgress(id) {
      let active = true; let timer = null;
      elements.indexProgress.hidden = false;
      elements.indexProgressBar.removeAttribute("value");
      elements.indexProgressText.textContent = "準備中…";
      async function poll() {
        try {
          const response = await fetch(`/api/semantic/status?id=${encodeURIComponent(id)}`, {cache: "no-store"});
          const state = await response.json();
          if (!active) return;
          const labels = {waiting: "準備中", model: "モデル準備中", scanning: "OCRファイル確認中", searching: "検索中", done: "完了", error: "処理失敗"};
          const device = state.device ? " / " + state.device.toUpperCase() : "";
          if (state.phase === "indexing" && state.total > 0) {
            const percent = Math.min(100, Math.floor(100 * state.completed / state.total));
            elements.indexProgressBar.max = state.total;
            elements.indexProgressBar.value = state.completed;
            elements.indexProgressText.textContent = `索引更新 ${state.completed}/${state.total} ページ (${percent}%)` + device;
          } else {
            elements.indexProgressBar.removeAttribute("value");
            elements.indexProgressText.textContent = (labels[state.phase] || "処理中") + "…" + device;
          }
        } catch (_) { /* Search response reports errors. */ }
        if (active) timer = setTimeout(poll, 1000);
      }
      poll();
      return () => { active = false; clearTimeout(timer); elements.indexProgress.hidden = true; };
    }
    async function searchResults() {
      if (!elements.keywords.value.trim()) { setStatus("キーワードを入力してください。"); return; }
      const params = buildQuery("json"); lastQuery = new URLSearchParams(params); updateDownloadButtons(); elements.searchButton.disabled = true;
      let stopProgress = () => {};
      if (elements.searchMode.value === "semantic") {
        const id = globalThis.crypto?.randomUUID?.() || String(Date.now()) + "-" + Math.random().toString(36).slice(2);
        params.set("progress_id", id); stopProgress = watchIndexProgress(id);
      }
      elements.viewerModal.classList.remove("open"); clearViewer("検索結果をクリックすると、ここにページ画像とハイライトが表示されます。"); setStatus("検索中です。少しお待ちください...");
      try {
        const response = await fetch(`/api/search?${params.toString()}`); const data = await response.json();
        if (!response.ok) throw new Error(data.error || "検索に失敗しました。");
        elements.summary.innerHTML = [`ヒット件数: ${data.total_hits}`, `表示件数: ${data.shown_hits}`, `キーワード: ${data.keywords.join(", ")}`].map((part) => `<span>${escapeHtml(part)}</span>`).join("");
        renderRows(data.hits); setStatus(data.truncated ? `検索完了。${data.shown_hits}件で打ち切っています。` : `検索完了。${data.total_hits}件見つかりました。`);
      } catch (error) { elements.summary.innerHTML = ""; renderRows([]); setStatus(error.message || "検索に失敗しました。"); }
      finally { stopProgress(); elements.searchButton.disabled = false; }
    }
    async function downloadResults(format) {
      if (!lastQuery) return; const params = new URLSearchParams(lastQuery); params.set("format", format);
      const response = await fetch(`/download?${params.toString()}`); const blob = await response.blob();
      const url = URL.createObjectURL(blob); const anchor = document.createElement("a"); anchor.href = url; anchor.download = `search_results.${format}`;
      document.body.appendChild(anchor); anchor.click(); anchor.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
    elements.searchMode.addEventListener("change", () => { elements.chunkingSetting.hidden = elements.searchMode.value !== "semantic"; });
    elements.searchButton.addEventListener("click", searchResults);
    elements.downloadCsv.addEventListener("click", () => downloadResults("csv")); elements.downloadTsv.addEventListener("click", () => downloadResults("tsv")); elements.downloadJson.addEventListener("click", () => downloadResults("json"));
    elements.closeModal.addEventListener("click", () => elements.viewerModal.classList.remove("open"));
    elements.viewerModal.addEventListener("click", (event) => { if (event.target === elements.viewerModal) elements.viewerModal.classList.remove("open"); });
    elements.navPagePrev.addEventListener("click", () => openAdjacentPage(-1));
    elements.navPageNext.addEventListener("click", () => openAdjacentPage(1));
    elements.navResultPrev.addEventListener("click", () => openAdjacentResult(-1));
    elements.navResultNext.addEventListener("click", () => openAdjacentResult(1));
    elements.zoomOut.addEventListener("click", () => applyZoom(currentZoom - 5));
    elements.zoomIn.addEventListener("click", () => applyZoom(currentZoom + 5));
    elements.zoomSlider.addEventListener("input", () => applyZoom(elements.zoomSlider.value));
    document.addEventListener("keydown", (event) => {
      if (!elements.viewerModal.classList.contains("open")) return;
      if (event.key === "ArrowUp") { event.preventDefault(); openAdjacentPage(-1); }
      else if (event.key === "ArrowDown") { event.preventDefault(); openAdjacentPage(1); }
      else if (event.key === "ArrowLeft") { event.preventDefault(); openAdjacentResult(-1); }
      else if (event.key === "ArrowRight") { event.preventDefault(); openAdjacentResult(1); }
      else if (event.key === "Escape") { elements.viewerModal.classList.remove("open"); }
    });
    applyZoom(currentZoom);
    for (const button of document.querySelectorAll(".tab-button")) {
      button.addEventListener("click", () => {
        for (const item of document.querySelectorAll(".tab-button")) {
          const active = item === button;
          item.classList.toggle("active", active);
          item.setAttribute("aria-selected", active ? "true" : "false");
        }
        for (const pane of document.querySelectorAll(".tab-pane")) pane.classList.toggle("active", pane.id === button.dataset.tab);
      });
    }
    function renderProcessStatus(data) {
      elements.processButton.disabled = Boolean(data.running);
      elements.processStatus.textContent = data.error || data.message || "待機中です。";
      const summary = data.summary || {};
      elements.metricImageCreated.textContent = summary.image_created || 0;
      elements.metricImageSkipped.textContent = summary.image_skipped || 0;
      elements.metricOcrCreated.textContent = summary.ocr_created || 0;
      elements.metricOcrSkipped.textContent = summary.ocr_skipped || 0;
      elements.metricImageFailed.textContent = summary.image_failed || 0;
      elements.metricOcrFailed.textContent = summary.ocr_failed || 0;
      elements.processLog.textContent = (data.logs && data.logs.length) ? data.logs.join("\\n") : "まだ処理ログはありません。";
      elements.processLog.scrollTop = elements.processLog.scrollHeight;
    }
    function clearSelectedUploads() {
      selectedUploads = [];
      elements.processFileInput.value = "";
      elements.processFolderInput.value = "";
      elements.processSelectionNote.textContent = "直接入力でも、Finder / エクスプローラーでの選択でも指定できます。`sources`外の指定は`sources`直下へコピーしてから処理します。";
    }
    function describeSelectedUploads(files) {
      if (!files.length) {
        clearSelectedUploads();
        return;
      }
      const names = [...new Set(files.map((file) => (file.webkitRelativePath || file.name).split("/")[0]))];
      elements.processTargetPath.value = names.join(", ");
      elements.processSelectionNote.textContent = `選択済み: ${names.join(", ")} (${files.length}件)。このまま開始すると、sources直下へ取り込みます。`;
    }
    async function pollProcessStatus() {
      const response = await fetch("/api/process/status");
      if (response.ok) renderProcessStatus(await response.json());
    }
    async function startProcess() {
      elements.processButton.disabled = true;
      elements.processStatus.textContent = "自動処理を開始しています...";
      let response;
      if (selectedUploads.length) {
        const form = new FormData();
        form.set("dpi", String(Number(elements.processDpi.value || 300)));
        form.set("image_format", elements.processFormat.value);
        form.set("device", elements.processDevice.value);
        form.set("ocr_engine", elements.processOcrEngine.value);
        form.set("target_path", elements.processTargetPath.value.trim());
        form.set("force", elements.processForce.checked ? "1" : "0");
        for (const file of selectedUploads) form.append("upload", file, file.webkitRelativePath || file.name);
        response = await fetch("/api/process/start", { method: "POST", body: form });
      } else {
        const payload = {
          dpi: Number(elements.processDpi.value || 300),
          image_format: elements.processFormat.value,
          device: elements.processDevice.value,
          ocr_engine: elements.processOcrEngine.value,
          target_path: elements.processTargetPath.value.trim(),
          force: elements.processForce.checked,
        };
        response = await fetch("/api/process/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      }
      const data = await response.json();
      renderProcessStatus(data);
      if (!response.ok) elements.processButton.disabled = false;
    }
    elements.processButton.addEventListener("click", startProcess);
    elements.processPickFiles.addEventListener("click", () => elements.processFileInput.click());
    elements.processPickFolder.addEventListener("click", () => elements.processFolderInput.click());
    elements.processFileInput.addEventListener("change", () => { selectedUploads = [...elements.processFileInput.files]; describeSelectedUploads(selectedUploads); });
    elements.processFolderInput.addEventListener("change", () => { selectedUploads = [...elements.processFolderInput.files]; describeSelectedUploads(selectedUploads); });
    elements.processTargetPath.addEventListener("input", () => { if (selectedUploads.length) clearSelectedUploads(); });
    window.setInterval(pollProcessStatus, 2000);
    pollProcessStatus();
  </script>
</body>
</html>
"""


def render_html(dataset: DatasetConfig) -> str:
    return (
        HTML_PAGE.replace("__DATASET_NAME__", html.escape(dataset.name))
        .replace("__DATASET_ROOT__", html.escape(str(dataset.root)))
        .replace('data-tab="processTab"', 'data-tab="processTab" hidden' if os.environ.get("OCR_SEARCH_DATA_ROOT") else 'data-tab="processTab"')
    )


def parse_multipart_form(content_type: str, body: bytes) -> tuple[dict[str, str], list[UploadedFile]]:
    message = BytesParser(policy=default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
    )
    fields: dict[str, str] = {}
    uploads: list[UploadedFile] = []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition") or ""
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename is None:
            fields[name] = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
            continue
        uploads.append(UploadedFile(filename=filename, content=payload))
    return fields, uploads


def normalize_uploaded_path(filename: str) -> Path:
    normalized = filename.replace("\\", "/").strip("/")
    if not normalized:
        raise ValueError("選択ファイル名が不正です。")
    path = Path(normalized)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(f"選択ファイル名が不正です: {filename}")
    return path


def import_uploaded_sources(dataset: DatasetConfig, uploads: list[UploadedFile]) -> list[str]:
    if not uploads:
        return []
    dataset.source_root.mkdir(parents=True, exist_ok=True)
    planned: list[tuple[Path, UploadedFile, Path]] = []
    source_root = dataset.source_root.resolve()
    imported_roots: list[str] = []
    for upload in uploads:
        rel_path = normalize_uploaded_path(upload.filename)
        destination = (dataset.source_root / rel_path).resolve()
        destination.relative_to(source_root)
        if destination.exists():
            raise FileExistsError(f"sources配下に同名ファイル/フォルダが既に存在します: {rel_path}")
        planned.append((destination, upload, rel_path))
        root_name = rel_path.parts[0]
        if root_name not in imported_roots:
            imported_roots.append(root_name)
    for destination, upload, _ in planned:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(upload.content)
    return imported_roots


def import_external_target(dataset: DatasetConfig, target_path: str) -> list[str]:
    raw_target = target_path.strip().strip('"').strip("'")
    if not raw_target:
        return []
    source_root = dataset.source_root.resolve()
    normalized = raw_target.replace("\\", "/")
    raw_path = Path(normalized).expanduser()
    candidate = raw_path.resolve() if raw_path.is_absolute() else (source_root / raw_path).resolve()
    if not candidate.exists():
        raise FileNotFoundError(f"対象パスが見つかりません: {target_path}")
    try:
        rel = candidate.relative_to(source_root)
    except ValueError:
        dataset.source_root.mkdir(parents=True, exist_ok=True)
        destination = dataset.source_root / candidate.name
        if destination.exists():
            raise FileExistsError(f"sources配下に同名ファイル/フォルダが既に存在します: {destination.name}")
        if candidate.is_file():
            if not is_pdf_file(candidate) and candidate.suffix.lower() not in search.IMAGE_EXTENSIONS:
                raise ValueError(f"PDFまたは画像ファイルを指定してください: {target_path}")
            shutil.copy2(candidate, destination)
        elif candidate.is_dir():
            if not source_files(candidate):
                raise ValueError(f"選択フォルダ内にPDFまたは画像ファイルが見つかりません: {target_path}")
            shutil.copytree(candidate, destination)
        else:
            raise ValueError(f"ファイルまたはフォルダを指定してください: {target_path}")
        rel = destination.resolve().relative_to(source_root)
    if candidate.is_file() and not is_pdf_file(candidate) and candidate.suffix.lower() not in search.IMAGE_EXTENSIONS:
        raise ValueError(f"PDFまたは画像ファイルを指定してください: {target_path}")
    target = source_root / rel
    if target.is_dir() and not source_files(target):
        raise ValueError(f"選択フォルダ内にPDFまたは画像ファイルが見つかりません: {target_path}")
    return [str(rel)]


def normalize_request_keywords(raw_keywords: str) -> list[str]:
    return search.normalize_keywords([raw_keywords])


def build_display_hits(dataset: DatasetConfig, keywords: list[str], ignore_case: bool, context_chars: int, ocr_engine: str | None = None, mode: str = "keyword", limit: int = 300, chunking: str = "layout", progress=None) -> list[DisplayHit]:
    effective_dataset = dataset.with_ocr_engine(ocr_engine)
    if not effective_dataset.ocr_root.is_dir() or (mode != "semantic" and next(effective_dataset.ocr_root.rglob("*.txt"), None) is None):
        raise ValueError(
            f"OCRテキストがありません。選択中のデータセット・OCRエンジンを確認し、"
            f"「PDF/画像からOCR作成」で処理してください。保存先: {effective_dataset.ocr_root}"
        )
    if mode == "semantic":
        from .semantic import semantic_search
        hits = semantic_search(effective_dataset, ",".join(keywords), limit, chunking=chunking, progress=progress)
    elif mode == "keyword":
        hits = search.search_dataset(effective_dataset, keywords, ignore_case, True, context_chars)
    else:
        raise ValueError("Unsupported search mode.")
    return [
        DisplayHit(
            source_path=search.display_source_path(effective_dataset.source_root, hit.source_path),
            page=hit.page,
            keywords=hit.matched_keywords,
            excerpt=hit.excerpt,
            ocr_rel=str(hit.txt_path.relative_to(effective_dataset.ocr_root)),
            score=hit.score,
            line_ids=hit.line_ids,
        )
        for hit in hits
    ]


def serialize_hits(hits: list[DisplayHit]) -> list[dict[str, object]]:
    sorted_hits = hits
    return [
        {
            "id": f"{index:03d}",
            "source_path": hit.source_path,
            "page": hit.page,
            "keywords": list(hit.keywords),
            "excerpt": hit.excerpt,
            "ocr_rel": hit.ocr_rel,
            "score": hit.score,
            "line_ids": list(hit.line_ids),
        }
        for index, hit in enumerate(sorted_hits, start=1)
    ]


def iter_textline_records(node: object):
    if isinstance(node, dict):
        if "text" in node and "boundingBox" in node:
            yield node
        for value in node.values():
            yield from iter_textline_records(value)
    elif isinstance(node, list):
        for value in node:
            yield from iter_textline_records(value)


def bounding_rect(points: list[list[float]]) -> tuple[float, float, float, float]:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def resolve_ocr_txt_path(dataset: DatasetConfig, ocr_rel: str) -> Path:
    txt_path = (dataset.ocr_root / ocr_rel).resolve()
    txt_path.relative_to(dataset.ocr_root.resolve())
    if txt_path.suffix != ".txt":
        raise FileNotFoundError(f"Unsupported OCR text path: {ocr_rel}")
    return txt_path


def resolve_json_path(dataset: DatasetConfig, ocr_rel: str) -> Path:
    return resolve_ocr_txt_path(dataset, ocr_rel).with_suffix(".json")


def resolve_image_path(dataset: DatasetConfig, json_path: Path, payload: dict) -> Path:
    json_rel = json_path.relative_to(dataset.ocr_root)
    imginfo = payload.get("imginfo", {})
    img_name = imginfo.get("img_name")
    if img_name:
        candidate = dataset.image_root / json_rel.parent / img_name
        if candidate.is_file():
            return candidate
    for ext in search.IMAGE_EXTENSIONS:
        candidate = dataset.image_root / json_rel.parent / f"{json_path.stem}{ext}"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"Image file not found for {json_path}")


def resolve_adjacent_page_ocr_rel(dataset: DatasetConfig, ocr_rel: str, step: int, ocr_engine: str | None = None) -> str | None:
    effective_dataset = dataset.with_ocr_engine(ocr_engine)
    txt_path = resolve_ocr_txt_path(effective_dataset, ocr_rel)
    if search.parse_page_number(txt_path) is None:
        return None
    siblings = sorted(
        txt_path.parent.glob("page-*.txt"),
        key=lambda path: (search.parse_page_number(path) if search.parse_page_number(path) is not None else -1, path.name),
    )
    try:
        current_index = siblings.index(txt_path)
    except ValueError:
        return None
    target_index = current_index + step
    if target_index < 0 or target_index >= len(siblings):
        return None
    return str(siblings[target_index].relative_to(effective_dataset.ocr_root))


def extract_page_detail(dataset: DatasetConfig, ocr_rel: str, keywords: list[str], ignore_case: bool, ocr_engine: str | None = None, line_ids: tuple[int, ...] = ()) -> dict[str, object]:
    dataset = dataset.with_ocr_engine(ocr_engine)
    txt_path = resolve_ocr_txt_path(dataset, ocr_rel)
    json_path = txt_path.with_suffix(".json")
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    imginfo = payload.get("imginfo", {})
    image_path = resolve_image_path(dataset, json_path, payload)
    source_path = search.resolve_source_path(dataset.ocr_root, dataset.source_root, txt_path)
    boxes: list[dict[str, object]] = []
    for record in iter_textline_records(payload.get("contents", [])):
        text = str(record.get("text", ""))
        haystack = text.casefold() if ignore_case else text
        matched = [keyword for keyword in keywords if (keyword.casefold() if ignore_case else keyword) in haystack]
        if not matched and record.get("id") not in line_ids:
            continue
        points = record.get("boundingBox") or []
        if not points:
            continue
        x, y, width, height = bounding_rect(points)
        boxes.append({"x": round(x, 2), "y": round(y, 2), "width": round(width, 2), "height": round(height, 2), "text": text, "keywords": matched})
    return {
        "source_path": search.display_source_path(dataset.source_root, source_path),
        "page": search.parse_page_number(Path(ocr_rel)),
        "ocr_rel": ocr_rel,
        "ocr_engine": dataset.ocr_engine,
        "image_url": f"/image?ocr_rel={quote(ocr_rel)}&ocr_engine={quote(dataset.ocr_engine)}",
        "image_width": imginfo.get("img_width") or 0,
        "image_height": imginfo.get("img_height") or 0,
        "boxes": boxes,
        "image_name": image_path.name,
        "prev_page_ocr_rel": resolve_adjacent_page_ocr_rel(dataset, ocr_rel, -1, ocr_engine),
        "next_page_ocr_rel": resolve_adjacent_page_ocr_rel(dataset, ocr_rel, 1, ocr_engine),
    }


def build_download_filename(keywords: list[str], fmt: str) -> str:
    keyword_part = "__".join(search.sanitize_filename_fragment(keyword) for keyword in keywords[:5])
    if len(keywords) > 5:
        keyword_part += f"__and_{len(keywords) - 5}_more"
    return f"search_{keyword_part or 'query'}.{fmt}"


def format_hits(dataset: DatasetConfig, hits: list[DisplayHit], fmt: str, ocr_engine: str | None = None) -> bytes:
    effective_dataset = dataset.with_ocr_engine(ocr_engine)
    search_hits = [
        search.SearchHit(
            source_path=Path(hit.source_path),
            page=hit.page,
            txt_path=Path(hit.ocr_rel),
            matched_keywords=hit.keywords,
            excerpt=hit.excerpt,
            score=hit.score,
        )
        for hit in hits
    ]
    if fmt == "csv":
        return search.build_csv_text(search_hits, effective_dataset, True).encode("utf-8-sig")
    if fmt == "tsv":
        return search.build_tsv_text(search_hits, effective_dataset, True).encode("utf-8")
    return search.build_json_text(search_hits, effective_dataset, True).encode("utf-8")


def make_handler(dataset: DatasetConfig):
    def update_ocr_indexes(started: bool):
        for engine in ("ndlkotenocr-lite", "ndlocr-lite"):
            root = dataset.with_ocr_engine(engine).ocr_root
            if started:
                index_session.begin_update(root)
            else:
                index_session.end_update(root)

    automation_runner = AutomationRunner(dataset, on_finish=lambda: update_ocr_indexes(False))
    index_progress = IndexProgress()

    class OCRHighlightHandler(BaseHTTPRequestHandler):
        server_version = "GenericOCRSearchGUI/1.0"

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                self.respond_html(render_html(dataset))
            elif parsed.path == "/api/search":
                self.handle_search(parsed.query)
            elif parsed.path == "/api/page_detail":
                self.handle_page_detail(parsed.query)
            elif parsed.path == "/api/semantic/status":
                self.respond_json(index_progress.snapshot(self.parse_query(parsed.query).get("id", "")))
            elif parsed.path == "/api/process/status":
                self.handle_process_status()
            elif parsed.path == "/download":
                self.handle_download(parsed.query)
            elif parsed.path == "/image":
                self.handle_image(parsed.query)
            else:
                self.respond_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            if os.environ.get("OCR_SEARCH_DATA_ROOT"):
                self.respond_json({"error": "外部資料は読み取り専用です。"}, status=HTTPStatus.FORBIDDEN)
                return
            parsed = urlparse(self.path)
            if parsed.path == "/api/process/start":
                self.handle_process_start()
                return
            self.respond_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def log_message(self, format: str, *args) -> None:
            return

        def parse_query(self, query: str) -> dict[str, str]:
            parsed = parse_qs(query, keep_blank_values=True)
            return {key: values[-1] for key, values in parsed.items()}

        def parse_search_request(self, query: str) -> tuple[list[str], bool, int, int]:
            params = self.parse_query(query)
            keywords = normalize_request_keywords(params.get("keywords", ""))
            ignore_case = params.get("ignore_case", "0") == "1"
            context_chars = int(params.get("context_chars", "40") or "40")
            max_results = max(int(params.get("max_results", "300") or "300"), 1)
            return keywords, ignore_case, context_chars, max_results

        def parse_ocr_engine(self, params: dict[str, str]) -> str:
            engine = params.get("ocr_engine") or dataset.ocr_engine
            if engine not in {"ndlkotenocr-lite", "ndlocr-lite"}:
                raise ValueError(f"Unsupported OCR engine: {engine}")
            return engine

        def handle_search(self, query: str) -> None:
            progress_id = ""
            try:
                params = self.parse_query(query)
                keywords, ignore_case, context_chars, max_results = self.parse_search_request(query)
                ocr_engine = self.parse_ocr_engine(params)
                if not keywords:
                    self.respond_json({"error": "キーワードを入力してください。"}, status=HTTPStatus.BAD_REQUEST)
                    return
                mode = params.get("mode", "keyword")
                # Semantic queries are natural language, including any commas.
                if mode == "semantic":
                    keywords = [params.get("keywords", "").strip()]
                progress = None
                if mode == "semantic":
                    progress_id = params.get("progress_id", "")
                    index_progress.update(progress_id, "waiting")
                    progress = lambda phase, completed, total, device=None: index_progress.update(progress_id, phase, completed, total, device)
                hits = build_display_hits(dataset, keywords, ignore_case, context_chars, ocr_engine, mode, 2147483647, params.get("chunking", "layout"), progress)
                index_progress.update(progress_id, "done")
                shown = hits[:max_results]
                self.respond_json({"keywords": keywords, "ocr_engine": ocr_engine, "total_hits": len(hits), "shown_hits": len(shown), "truncated": len(shown) < len(hits), "hits": serialize_hits(shown)})
            except ValueError as exc:
                index_progress.update(progress_id, "error")
                self.respond_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                index_progress.update(progress_id, "error")
                self.respond_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

        def handle_process_status(self) -> None:
            self.respond_json(automation_runner.snapshot())

        def handle_process_start(self) -> None:
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw_body = self.rfile.read(length) if length else b"{}"
                content_type = self.headers.get("Content-Type", "")
                imported_paths: list[str] = []
                if content_type.startswith("multipart/form-data"):
                    fields, uploads = parse_multipart_form(content_type, raw_body)
                    payload: dict[str, object] = fields
                    imported_paths = import_uploaded_sources(dataset, uploads)
                else:
                    payload = json.loads(raw_body.decode("utf-8") or "{}")
                dpi = int(payload.get("dpi", 300) or 300)
                image_format = str(payload.get("image_format", "jpg") or "jpg")
                device = str(payload.get("device", "cpu") or "cpu")
                ocr_engine = str(payload.get("ocr_engine", dataset.ocr_engine) or dataset.ocr_engine)
                target_path = str(payload.get("target_path", "") or "")
                force_raw = payload.get("force", False)
                force = force_raw if isinstance(force_raw, bool) else str(force_raw) == "1"
                if image_format not in {"jpg", "png"}:
                    self.respond_json({"error": "Unsupported image format."}, status=HTTPStatus.BAD_REQUEST)
                    return
                if device not in {"cpu", "cuda"}:
                    self.respond_json({"error": "Unsupported device."}, status=HTTPStatus.BAD_REQUEST)
                    return
                if ocr_engine not in {"ndlkotenocr-lite", "ndlocr-lite"}:
                    self.respond_json({"error": "Unsupported OCR engine."}, status=HTTPStatus.BAD_REQUEST)
                    return
                if not imported_paths and target_path.strip():
                    imported_paths = import_external_target(dataset, target_path)
                update_ocr_indexes(True)
                try:
                    ok, message = automation_runner.start(
                        dpi=dpi,
                        image_format=image_format,
                        device=device,
                        ocr_engine=ocr_engine,
                        target_path="" if imported_paths else target_path,
                        target_paths=imported_paths,
                        force=force,
                        python=sys.executable,
                    )
                except Exception:
                    update_ocr_indexes(False)
                    raise
                if not ok:
                    update_ocr_indexes(False)
                status = HTTPStatus.OK if ok else HTTPStatus.CONFLICT
                snapshot = automation_runner.snapshot()
                if imported_paths:
                    snapshot["message"] = f"{message} 取り込み対象: {', '.join(imported_paths)}"
                else:
                    snapshot["message"] = message
                self.respond_json(snapshot, status=status)
            except Exception as exc:
                self.respond_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

        def handle_page_detail(self, query: str) -> None:
            try:
                params = self.parse_query(query)
                ocr_rel = params.get("ocr_rel", "")
                keywords = normalize_request_keywords(params.get("keywords", ""))
                ignore_case = params.get("ignore_case", "0") == "1"
                ocr_engine = self.parse_ocr_engine(params)
                if not ocr_rel:
                    self.respond_json({"error": "ocr_rel is required."}, status=HTTPStatus.BAD_REQUEST)
                    return
                line_ids = tuple(int(x) for x in params.get("line_ids", "").split(",") if x)
                self.respond_json(extract_page_detail(dataset, ocr_rel, keywords, ignore_case, ocr_engine, line_ids))
            except Exception as exc:
                self.respond_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

        def handle_download(self, query: str) -> None:
            try:
                params = self.parse_query(query)
                fmt = params.get("format", "csv")
                if fmt not in {"csv", "tsv", "json"}:
                    self.respond_json({"error": "Unsupported format."}, status=HTTPStatus.BAD_REQUEST)
                    return
                ocr_engine = self.parse_ocr_engine(params)
                keywords, ignore_case, context_chars, _ = self.parse_search_request(query)
                mode = params.get("mode", "keyword")
                if mode == "semantic":
                    keywords = [params.get("keywords", "").strip()]
                hits = build_display_hits(dataset, keywords, ignore_case, context_chars, ocr_engine, mode, self.parse_search_request(query)[3], params.get("chunking", "layout"))
                body = format_hits(dataset, hits, fmt, ocr_engine)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(build_download_filename(keywords, fmt))}")
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                self.respond_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

        def handle_image(self, query: str) -> None:
            try:
                params = self.parse_query(query)
                ocr_rel = params.get("ocr_rel", "")
                ocr_engine = self.parse_ocr_engine(params)
                effective_dataset = dataset.with_ocr_engine(ocr_engine)
                json_path = resolve_json_path(effective_dataset, ocr_rel)
                payload = json.loads(json_path.read_text(encoding="utf-8"))
                image_path = resolve_image_path(effective_dataset, json_path, payload)
                body = image_path.read_bytes()
                mime_type, _ = mimetypes.guess_type(image_path.name)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime_type or "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                self.respond_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

        def respond_html(self, html: str, status: HTTPStatus = HTTPStatus.OK) -> None:
            body = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def respond_json(self, payload: dict[str, object], status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return OCRHighlightHandler


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Launch the generic OCR search GUI.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--dataset", default="default")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--no-browser", action="store_true", help="Do not open the browser automatically.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    dataset = load_config(args.config, args.dataset)
    if not os.environ.get("OCR_SEARCH_DATA_ROOT"):
        dataset.source_root.mkdir(parents=True, exist_ok=True)
        dataset.image_root.mkdir(parents=True, exist_ok=True)
        dataset.ocr_root.mkdir(parents=True, exist_ok=True)
        dataset.with_ocr_engine("ndlkotenocr-lite").ocr_root.mkdir(parents=True, exist_ok=True)
        dataset.with_ocr_engine("ndlocr-lite").ocr_root.mkdir(parents=True, exist_ok=True)
    server = ReusableThreadingHTTPServer((args.host, args.port), make_handler(dataset))
    browser_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
    url = f"http://{browser_host}:{args.port}"
    print(f"OCR search GUI running at {url}")
    print(f"Dataset: {dataset.name}")
    print("Press Ctrl+C to stop.")
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
