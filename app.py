from __future__ import annotations

import csv
import io
import json
import os
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hmac
from typing import Any

from flask import Flask, Request as FlaskRequest, render_template, request, url_for
from werkzeug.exceptions import RequestEntityTooLarge

class MemoryOnlyRequest(FlaskRequest):
    """Keep multipart upload streams in memory; upload size is capped below."""
    def _get_file_stream(self, total_content_length, content_type, filename=None, content_length=None):
        return io.BytesIO()


app = Flask(__name__)
app.request_class = MemoryOnlyRequest
app.config["SECRET_KEY"] = os.environ.get("FLASK_SECRET_KEY", "")
app.config["MAX_CONTENT_LENGTH"] = 15 * 1024 * 1024  # 15 MiB upload limit
app.config["MAX_FORM_MEMORY_SIZE"] = 2 * 1024 * 1024
app.config["MAX_FORM_PARTS"] = 30

MAX_ROWS = 20_000
CENT = Decimal("0.01")
ZERO = Decimal("0")


def parse_decimal(value: Any, field_name: str) -> Decimal:
    """Parse decimal values without binary floating-point arithmetic."""
    raw = str(value if value is not None else "").strip()
    if not raw:
        raise ValueError(f"O campo '{field_name}' contém um valor vazio.")
    raw = raw.replace("\u00a0", "").replace(" ", "")
    raw = raw.replace("$", "").replace("€", "").replace("£", "")
    # Accept either 1234.56 or 1234,56. If both separators exist, the last is decimal.
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        raw = raw.replace(",", ".")
    raw = re.sub(r"^[A-Za-z]{3}", "", raw)
    raw = raw.replace("%", "")
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"Valor inválido no campo '{field_name}': {value!r}.") from exc
    if not number.is_finite():
        raise ValueError(f"Valor não finito no campo '{field_name}'.")
    if len(number.as_tuple().digits) > 24 or number.adjusted() > 18 or number.adjusted() < -8:
        raise ValueError(f"O valor no campo '{field_name}' está fora dos limites financeiros aceites.")
    return number


def money(value: Decimal) -> str:
    return str(value.quantize(CENT, rounding=ROUND_HALF_UP))


def read_csv_upload(file_storage) -> tuple[list[str], list[dict[str, str]]]:
    if not file_storage or not file_storage.filename:
        raise ValueError("Seleciona um ficheiro CSV.")
    if not file_storage.filename.lower().endswith(".csv"):
        raise ValueError("Por segurança, esta versão aceita apenas ficheiros .csv.")

    raw = file_storage.stream.read()
    if not raw:
        raise ValueError("O ficheiro está vazio.")
    if len(raw) > 15 * 1024 * 1024:
        raise ValueError("O ficheiro excede o limite de 15 MiB.")

    text = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Não foi possível descodificar o CSV. Guarda-o em UTF-8.")

    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel

    reader = csv.DictReader(io.StringIO(text, newline=""), dialect=dialect)
    original_headers = reader.fieldnames or []
    normalized_headers = [str(h).strip() for h in original_headers if h is not None]
    if len(normalized_headers) != len(original_headers):
        raise ValueError("O CSV contém um cabeçalho vazio ou inválido.")
    reader.fieldnames = normalized_headers
    headers = normalized_headers
    if len(headers) < 2:
        raise ValueError("O CSV precisa de ter cabeçalhos e pelo menos duas colunas.")
    if len(set(headers)) != len(headers):
        raise ValueError("O CSV contém nomes de colunas repetidos. Corrige os cabeçalhos.")

    rows: list[dict[str, str]] = []
    for row in reader:
        if row is None or not any(str(v or "").strip() for v in row.values()):
            continue
        if len(rows) >= MAX_ROWS:
            raise ValueError(f"O ficheiro excede o limite de {MAX_ROWS:,} linhas.")
        clean = {str(k).strip(): str(v or "").strip() for k, v in row.items() if k is not None}
        rows.append(clean)
    if not rows:
        raise ValueError("O CSV não contém transações para analisar.")
    return headers, rows


def audit_transactions(
    rows: list[dict[str, str]],
    amount_column: str,
    fee_column: str,
    transaction_id_column: str,
    fee_rate_percent: Decimal,
    fixed_fee: Decimal,
    currency: str,
    tolerance: Decimal,
) -> dict[str, Any]:
    results: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    duplicate_count = 0
    fee_issue_count = 0
    total_amount = ZERO
    total_actual_fees = ZERO
    total_expected_fees = ZERO
    total_overcharge = ZERO

    for line_number, row in enumerate(rows, start=2):
        transaction_id = row.get(transaction_id_column, "").strip() if transaction_id_column else ""
        amount = parse_decimal(row.get(amount_column), amount_column)
        actual_fee = parse_decimal(row.get(fee_column), fee_column)
        if amount < ZERO:
            raise ValueError(f"Linha {line_number}: o valor da transação não pode ser negativo.")
        if actual_fee < ZERO:
            raise ValueError(f"Linha {line_number}: a comissão não pode ser negativa.")

        expected_fee = ((amount * fee_rate_percent / Decimal("100")) + fixed_fee).quantize(CENT, rounding=ROUND_HALF_UP)
        actual_fee_rounded = actual_fee.quantize(CENT, rounding=ROUND_HALF_UP)
        difference = (actual_fee_rounded - expected_fee).quantize(CENT, rounding=ROUND_HALF_UP)
        duplicate = bool(transaction_id and transaction_id in seen_ids)
        if transaction_id:
            seen_ids.add(transaction_id)

        flags: list[str] = []
        if duplicate:
            flags.append("ID_DUPLICADO")
            duplicate_count += 1
        if difference > tolerance:
            flags.append("COMISSAO_ACIMA_DO_CONTRATO")
            fee_issue_count += 1
            total_overcharge += difference

        total_amount += amount
        total_actual_fees += actual_fee_rounded
        total_expected_fees += expected_fee
        results.append({
            "line": str(line_number),
            "transaction_id": transaction_id,
            "amount": money(amount),
            "actual_fee": money(actual_fee_rounded),
            "expected_fee": money(expected_fee),
            "difference": money(difference),
            "status": " | ".join(flags) if flags else "SEM_DIVERGENCIA_DETETADA",
        })

    return {
        "currency": currency,
        "rows_checked": len(rows),
        "duplicate_count": duplicate_count,
        "fee_issue_count": fee_issue_count,
        "total_amount": money(total_amount),
        "total_actual_fees": money(total_actual_fees),
        "total_expected_fees": money(total_expected_fees),
        "potential_overcharge": money(total_overcharge),
        "results": results,
    }


def csv_report_data_uri_payload(audit: dict[str, Any]) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Relatorio de auditoria financeira"])
    writer.writerow(["Moeda", audit["currency"]])
    writer.writerow(["Linhas analisadas", audit["rows_checked"]])
    writer.writerow(["IDs duplicados", audit["duplicate_count"]])
    writer.writerow(["Comissoes acima do contrato", audit["fee_issue_count"]])
    writer.writerow(["Possivel excesso de comissoes", audit["potential_overcharge"]])
    writer.writerow([])
    writer.writerow(["Linha", "ID da transacao", "Valor", "Comissao cobrada", "Comissao contratual", "Diferenca", "Resultado"])
    for item in audit["results"]:
        writer.writerow([item["line"], item["transaction_id"], item["amount"], item["actual_fee"], item["expected_fee"], item["difference"], item["status"]])
    # UTF-8 BOM helps spreadsheet programs display accented text correctly.
    return "\ufeff" + output.getvalue()


@app.before_request
def require_private_access():
    if request.endpoint == "health":
        return None
    password = os.environ.get("APP_ACCESS_PASSWORD", "")
    if not password:
        return ("A aplicação está bloqueada: configura APP_ACCESS_PASSWORD no ambiente do servidor.", 503)
    auth = request.authorization
    supplied = auth.password if auth and auth.type == "basic" else ""
    if not hmac.compare_digest(supplied or "", password):
        return ("Autenticação necessária.", 401, {"WWW-Authenticate": 'Basic realm="Financial Control System"'})
    return None


@app.get("/")
def index():
    return render_template("index.html", headers=None, audit=None, report_json=None)


@app.post("/audit")
def run_audit():
    try:
        headers, rows = read_csv_upload(request.files.get("file"))
        amount_column = request.form.get("amount_column", "")
        fee_column = request.form.get("fee_column", "")
        transaction_id_column = request.form.get("transaction_id_column", "")
        if amount_column not in headers or fee_column not in headers:
            raise ValueError("Seleciona colunas válidas para o valor da transação e a comissão.")
        if transaction_id_column and transaction_id_column not in headers:
            raise ValueError("A coluna do identificador não é válida.")
        rate = parse_decimal(request.form.get("fee_rate_percent"), "percentagem contratual")
        fixed_fee = parse_decimal(request.form.get("fixed_fee"), "comissão fixa")
        tolerance = parse_decimal(request.form.get("tolerance", "0.01"), "tolerância")
        currency = request.form.get("currency", "USD").strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError("A moeda deve ser um código de três letras, por exemplo USD ou MZN.")
        if rate < ZERO or rate > Decimal("100"):
            raise ValueError("A percentagem deve estar entre 0 e 100.")
        if fixed_fee < ZERO or tolerance < ZERO:
            raise ValueError("A comissão fixa e a tolerância não podem ser negativas.")

        audit = audit_transactions(rows, amount_column, fee_column, transaction_id_column, rate, fixed_fee, currency, tolerance)
        report_csv = csv_report_data_uri_payload(audit)
        report_json = json.dumps({"csv": report_csv}, ensure_ascii=False).replace("<", "\\u003c")
        return render_template("index.html", headers=headers, audit=audit, report_json=report_json)
    except (ValueError, RequestEntityTooLarge) as exc:
        message = str(exc) if not isinstance(exc, RequestEntityTooLarge) else "O ficheiro excede o limite de 15 MiB."
        return render_template("index.html", headers=None, audit=None, report_json=None, error=message), 400


@app.errorhandler(413)
def too_large(_error):
    return render_template("index.html", headers=None, audit=None, report_json=None, error="O ficheiro excede o limite de 15 MiB."), 413


@app.get("/health")
def health():
    return {"status": "ok", "service": "financial-control-system", "version": "0.1.0"}, 200


if __name__ == "__main__":
    if not app.config["SECRET_KEY"]:
        raise RuntimeError("Define FLASK_SECRET_KEY antes de iniciar o servidor.")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
    
