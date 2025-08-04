#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
单文件 PyQt5 GUI：选择发票目录 → 合并 PDF → 实时日志 + 进度条 → 显示总金额
"""
import os
import sys
import logging
import re
from decimal import Decimal, ROUND_HALF_UP
from typing import List

from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtWidgets import (QApplication, QWidget, QVBoxLayout, QPushButton,
                             QFileDialog, QTextEdit, QProgressBar, QMessageBox)

# ------------------ 下面是把 merge_invoices.py 原封不动贴进来 ------------------
import fitz           # PyMuPDF
import pdfplumber

TOTAL_RE_LIST = [
    re.compile(
        r'价税合计[（(]大写[）)].*?[（(]小写[）)][￥¥]?\s*([0-9]+\.?[0-9]*)',
        re.I
    ),
    re.compile(r'价税合计[（(]小写[）)]\s*[:：]?\s*￥?\s*([0-9,，.]+)', re.I),
    re.compile(r'合计金额[￥¥]?\s*([0-9,，.]+)', re.I),
    re.compile(r'总计[￥¥]?\s*([0-9,，.]+)', re.I),
]


def extract_amount(pdf_path: str) -> Decimal:
    """单张发票提取金额，返回 Decimal；失败返回 0"""
    amount = Decimal('0.00')
    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                text = page.extract_text() or ''
                for regex in TOTAL_RE_LIST:
                    m = regex.search(text)
                    if m:
                        amt_str = m.group(1).replace(',', '').replace('，', '')
                        try:
                            amount = Decimal(amt_str)
                        except Exception:
                            continue
                        return amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

                tables = page.extract_tables()
                for table in tables or []:
                    for row in table:
                        row_text = ''.join(filter(None, row))
                        for regex in TOTAL_RE_LIST:
                            m = regex.search(row_text)
                            if m:
                                amt_str = m.group(1).replace(',', '').replace('，', '')
                                try:
                                    amount = Decimal(amt_str)
                                except Exception:
                                    continue
                                return amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except Exception as e:
        logging.warning("解析失败 [%s] : %s", os.path.basename(pdf_path), e)
    return Decimal('0.00')


def merge_pdfs_with_amount(folder: str) -> Decimal:
    """合并指定目录下所有 pdf，返回总金额"""
    if not os.path.isdir(folder):
        raise ValueError(f"目录不存在：{folder}")

    pdf_files: List[str] = []
    for root, _, files in os.walk(folder):
        for f in sorted(files):
            if f.lower().endswith('.pdf'):
                pdf_files.append(os.path.join(root, f))

    if not pdf_files:
        raise ValueError("目录下没有找到任何 PDF 文件！")

    logging.info("共发现 %d 个 PDF 文件，开始合并并计算金额...", len(pdf_files))

    merged_doc = fitz.open()
    total_amount = Decimal('0.00')

    for idx, fp in enumerate(pdf_files, 1):
        logging.info("处理 [%2d/%d] %s", idx, len(pdf_files), os.path.basename(fp))
        try:
            src = fitz.open(fp)
            merged_doc.insert_pdf(src)
            src.close()
        except Exception as e:
            logging.error("无法读取 PDF：%s (%s)", fp, e)
            continue

        amt = extract_amount(fp)
        logging.debug("  -> 提取金额：%s", amt)
        total_amount += amt

    out_path = os.path.abspath(f'./Total{total_amount}.pdf')
    merged_doc.set_metadata({
        'title': 'Merged Invoices',
        'subject': f'发票总金额：￥{total_amount}',
    })
    merged_doc.save(out_path)
    merged_doc.close()
    logging.info("合并完成，文件保存：%s", out_path)
    return total_amount, out_path
# ----------------------------------------------------------------------------


class Worker(QThread):
    """后台线程：做合并 + 计算"""
    log     = pyqtSignal(str)      # 实时日志
    prog    = pyqtSignal(int)      # 进度 0-100
    done    = pyqtSignal(Decimal, str)  # 总金额、输出文件路径

    def __init__(self, folder: str):
        super().__init__()
        self.folder = folder

    def run(self):
        # 把 logging 重定向到 GUI
        class QtLogHandler(logging.Handler):
            def __init__(self, signal):
                super().__init__()
                self.signal = signal
            def emit(self, record):
                self.signal.emit(self.format(record))

        root = logging.getLogger()
        root.setLevel(logging.INFO)
        root.handlers.clear()
        root.addHandler(QtLogHandler(self.log))

        try:
            total, out_path = merge_pdfs_with_amount(self.folder)
            self.done.emit(total, out_path)
        except Exception as e:
            logging.error(str(e))
            self.done.emit(Decimal('0.00'), '')


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("发票合并工具")
        self.resize(600, 450)

        self.btn_select = QPushButton("选择发票目录")
        self.btn_merge  = QPushButton("合并并计算")
        self.btn_merge.setEnabled(False)

        self.log_view = QTextEdit(readOnly=True)
        self.progress = QProgressBar()
        self.progress.setTextVisible(True)

        layout = QVBoxLayout(self)
        layout.addWidget(self.btn_select)
        layout.addWidget(self.btn_merge)
        layout.addWidget(self.progress)
        layout.addWidget(self.log_view)

        self.folder = ""
        self.btn_select.clicked.connect(self.choose_folder)
        self.btn_merge.clicked.connect(self.start_merge)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择发票目录")
        if folder:
            self.folder = folder
            self.btn_merge.setEnabled(True)
            self.log_view.clear()
            self.log_view.append(f"已选择目录：{folder}")

    def start_merge(self):
        self.btn_merge.setEnabled(False)
        self.progress.setValue(0)
        self.worker = Worker(self.folder)
        self.worker.log.connect(self.log_view.append)
        self.worker.prog.connect(self.progress.setValue)
        self.worker.done.connect(self.on_done)
        self.worker.start()

    def on_done(self, total: Decimal, out_path: str):
        self.btn_merge.setEnabled(True)
        if total > 0:
            QMessageBox.information(
                self, "完成",
                f"合并成功！\n总金额：￥{total}\n\n文件已保存：\n{out_path}"
            )
            # 自动打开所在文件夹
            if os.name == 'nt':
                os.startfile(out_path)
            elif sys.platform == 'darwin':
                os.system(f'open "{out_path}"')
            else:
                os.system(f'xdg-open "{out_path}"')


if __name__ == '__main__':
    app = QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec_())