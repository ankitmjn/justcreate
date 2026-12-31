#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p data/invoice-tools
umask 077
xcrun clang -O2 -fobjc-arc -framework Foundation -framework Vision -framework PDFKit -framework AppKit \
  replylane/native/invoice_ocr.m -o data/invoice-tools/vision-ocr.new
mv data/invoice-tools/vision-ocr.new data/invoice-tools/vision-ocr
