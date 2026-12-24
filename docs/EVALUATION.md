# Evaluation report

All numbers come from running the code in `evaluation/`. The generated output is in
[`evaluation/results/report.md`](../evaluation/results/report.md), and every single mistake is listed in
`report.json`.

**Setup:** Windows 11, Intel Core Ultra 5 125U with 12 cores and 14 threads, Python 3.13.17, Tesseract 5.4.0,
rules only. No LLM was called, so these results do not say anything about LLM accuracy.
See [Measuring the LLM](#measuring-the-llm).

## Dataset

186 generated files with 560 labelled invoices from 12 fictional suppliers in five currencies:

- PDFs with text, multi-page invoices, and bundles of ten invoices with a cover page
- scanned PDFs, JPG, PNG and multi-page TIFF in three qualities, with skew, noise, blur, shadow and low contrast
- XLSX, XLS and CSV registers, exports with one row per item, and invoices laid out as a form
- eight broken files: locked, damaged, truncated, empty, or a program with a PDF name

About 30% of the invoices have a planted defect, such as a missing number or a wrong total. The label then
says that the value is missing, so inventing one counts as a mistake.

## Results

| Metric | Result |
|---|---|
| Field accuracy | 99.3% of 4,480 values |
| Line item F1 | 99.0% |
| Values invented where the document has none | 0 |
| Document success rate | 100% (178 of 178) |
| Document failure rate | 0% |
| Broken files reported with the right error | 8 of 8 |
| Accepted without review and fully correct | 317 of 320 (99.1%) |
| Correct invoices sent to review anyway | 23 of 340 |

A line item counts as correct only when its description, quantity, unit price and amount are all right.

The accepted invoices matter most in practice. Of the 30 wrong or missing header values, 29 were in invoices
that the system sent to review by itself. Three accepted invoices had a mistake: a poor scan where OCR read the
date 11 July as 14 July, and two scanned receipts with an error in one line item.

### Layouts the system had not seen

Three of the six PDF layouts were written after the extraction rules, and measured before any change:

| New layouts | First run | After fixes, this computer |
|---|---|---|
| Field accuracy, digital PDF | 99.3% | 99.5% |
| Line item F1, digital PDF | 63.5% | 100.0% |
| Line item F1, good scans | 66.0% | 95.8% |
| Line item F1, poor scans | 66.7% | 92.2% |

The first column is the fairer estimate for a new supplier. Dates, names and totals carried over well. Line
items did not: till receipts print quantity and price below the product, and one table had a separate unit
column. Both cases are now handled. The original report is
[kept here](../evaluation/results/first_run_new_layouts.md).

### Processing time

| Type | Median per file | 95th percentile |
|---|---|---|
| PDF with text | 0.09 s | 0.10 s |
| Scanned PDF, one page | 1.46 s | 1.92 s |
| Image | 1.43 s | 1.79 s |
| XLSX, XLS, CSV | 0.16 to 0.18 s | up to 0.20 s |

| Large PDF | Time | Pages per second | Peak memory |
|---|---|---|---|
| 1,000 pages with text, 1,000 invoices | 9.8 s | 102 | 206 MB |
| 1,000 scanned pages, 1,000 invoices | 6 min 12 s | 2.7 | 896 MB |

OCR takes almost all of the time for scans, so it gets faster with more CPU cores.

### Validation

All 194 planted defects were found.

| Planted defect | Caught |
|---|---|
| Missing number, date, customer, or subtotal and tax | 143 of 143 |
| Wrong total | 37 of 37 |
| Wrong line amount | 14 of 14 |

## What still goes wrong

- **Look-alike characters.** Most wrong invoice numbers are `SI/26/…` read as `S1/26/…`. In this typeface the
  two look nearly the same. The system marks them for review.
- **Dates such as 03/04/2026.** The order of day and month cannot be known. The system picks one reading and asks.
- **Poor scans.** Tesseract sometimes skips an amount. The missing value is reported, not filled in.

## Limits of this evaluation

The dataset is generated. It is good for comparing versions and finding errors, but real documents are more
varied: stamps, handwriting, folds, logos and unusual wording. Expect lower accuracy on them. Before using the
system in production, label a few hundred real documents and run the same evaluation. The format of
`labels.json` is simple, and `--dataset` accepts any folder.

## Measuring the LLM

Set `LLM_PROVIDER`, `LLM_API_KEY` and `EXTRACTION_MODE` in `.env` and run:

```bash
python -m evaluation.evaluate --output evaluation/results_llm
```

The provider code itself is tested against a local server that imitates both APIs.
