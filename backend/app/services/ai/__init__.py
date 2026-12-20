"""
RC90 WP-09 — the AI layer (Р76: Anthropic directly, the firm's key and model in
the settings; Р92: ЕГН/IBAN hidden before AI; CLAUDE.md §4: original first).

    provider        the one adapter over the official ``anthropic`` SDK
    settings        the firm's AI settings (switch, model, encrypted key)
    redact          ЕГН / IBAN redaction
    files           stored originals (load by file_id / store a photo first)
    receipt_reader  read_receipt(file_id) -> lines with confidence -> ocr_invoice_intake
"""
