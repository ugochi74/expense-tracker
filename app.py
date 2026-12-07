import os
import time
import io
import calendar
from collections import defaultdict
from datetime import datetime
from datetime import date
from email.utils import parseaddr
from decimal import Decimal, InvalidOperation
from functools import wraps
from pathlib import Path
from flask import Flask, flash, redirect, render_template, request, session, url_for, send_file
from supabase import create_client

def load_local_env(path=Path(__file__).with_name(".env")):
    """Load simple KEY=VALUE settings for local runs without overriding exports."""
    try:
        with open(path, encoding="utf-8") as env_file:
            for line in env_file:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key, value = key.strip(), value.strip()
                if key and key not in os.environ:
                    os.environ[key] = value.strip('"').strip("'")
    except OSError:
        pass

load_local_env()

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-me-in-production")
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_ANON_KEY = os.environ.get("SUPABASE_ANON_KEY")
supabase = create_client(SUPABASE_URL, SUPABASE_ANON_KEY) if SUPABASE_URL and SUPABASE_ANON_KEY else None

# How many seconds before actual expiry we proactively refresh the token.
# This avoids a request failing right at the boundary.
TOKEN_REFRESH_BUFFER_SECONDS = 60


def store_session(auth_session):
    """Save everything needed to authenticate and later refresh, from a Supabase auth session."""
    session["access_token"] = auth_session.access_token
    session["refresh_token"] = auth_session.refresh_token
    # expires_at is not guaranteed by Supabase and can come back as None —
    # fall back to computing it from expires_in (which is always present)
    # so downstream expiry math never operates on None.
    session["expires_at"] = auth_session.expires_at or (time.time() + auth_session.expires_in)


def data_client():
    """
    Return a Supabase client authenticated as the current user for RLS.
    Automatically refreshes the access token if it has expired or is about
    to, using the stored refresh token — this is what was missing before,
    and is why queries started failing with "JWT expired" after ~1 hour.
    """
    if not supabase:
        raise RuntimeError("Supabase is not configured")

    access_token = session.get("access_token")
    refresh_token = session.get("refresh_token")
    expires_at = session.get("expires_at") or 0  # treat missing/None as "already expired"

    if not access_token or not refresh_token:
        raise RuntimeError("Supabase session is missing")

    if time.time() >= expires_at - TOKEN_REFRESH_BUFFER_SECONDS:
        try:
            refreshed = supabase.auth.refresh_session(refresh_token)
            store_session(refreshed.session)
            access_token = refreshed.session.access_token
        except Exception as exc:
            # The refresh token itself is invalid/expired — the user genuinely
            # needs to log in again, not just retry.
            session.clear()
            raise RuntimeError("Your session has expired. Please log in again.") from exc

    client = create_client(SUPABASE_URL, SUPABASE_ANON_KEY)
    client.postgrest.auth(access_token)
    return client


def required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        return view(*args, **kwargs) if session.get("user") else redirect(url_for("login"))
    return wrapped


def user(): return session.get("user")


def valid_email(value):
    """Return a normalized email only when it has a real local/domain part."""
    address = (value or "").strip().lower()
    _, parsed = parseaddr(address)
    if parsed != address or "@" not in address:
        return None
    local, domain = address.rsplit("@", 1)
    return address if local and domain and "." in domain else None


def auth_ready():
    if supabase is None:
        flash("Authentication is not configured. Set SUPABASE_URL and SUPABASE_ANON_KEY.", "error")
        return False
    return True


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("username", "").strip()
        email = valid_email(request.form.get("email"))
        password = request.form.get("password", "")
        if not name or not email or len(password) < 8:
            flash("Enter a username, valid email, and password of at least 8 characters.", "error")
        elif not auth_ready():
            pass
        else:
            try:
                result = supabase.auth.sign_up({"email": email, "password": password, "options": {"data": {"username": name}}})
                if result.user and result.session:
                    session["user"] = {"id": result.user.id, "email": result.user.email, "username": name}
                    store_session(result.session)
                    return redirect(url_for("home"))
                flash("Account created. Check your email to verify your address before signing in.", "success"); return redirect(url_for("login"))
            except Exception as exc:
                app.logger.warning("Signup failed: %s", exc)
                flash("Unable to create that account. The email may already be registered or the service is unavailable.", "error")
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = valid_email(request.form.get("email"))
        password = request.form.get("password", "")
        if not email or not password:
            flash("Enter a valid email and password.", "error")
            return render_template("login.html")
        if not auth_ready():
            return render_template("login.html")
        try:
            result = supabase.auth.sign_in_with_password({"email": email, "password": password})
            u = result.user
            confirmed_at = getattr(u, "email_confirmed_at", None) or getattr(u, "confirmed_at", None)
            if not u or not confirmed_at:
                flash("Verify your email address before signing in.", "error"); return render_template("login.html")
            metadata = u.user_metadata or {}
            session["user"] = {"id": u.id, "email": u.email, "username": metadata.get("username", u.email.split("@")[0])}
            store_session(result.session)
            return redirect(url_for("home"))
        except Exception as exc:
            app.logger.info("Login failed for %s: %s", email, exc)
            error_code = str(getattr(exc, "code", "")).lower()
            error_text = str(exc).lower()
            if "email_not_confirmed" in error_code or "email not confirmed" in error_text:
                flash("Verify your email address before signing in.", "error")
            elif "invalid login credentials" in error_text or "invalid email or password" in error_text:
                flash("Invalid email or password.", "error")
            else:
                flash("Unable to sign in right now. Please try again.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout(): session.clear(); return redirect(url_for("login"))


@app.route("/")
@required
def home():
    try:
        client = data_client()
        income = client.table("income").select("id,source,amount,date").eq("user_id", user()["id"]).order("date", desc=True).order("id", desc=True).execute().data
        expenses = client.table("expenses").select("id,item,cost,date,category_id").eq("user_id", user()["id"]).order("date", desc=True).order("id", desc=True).execute().data
        plans = client.table("plans").select("id,goal,target_amount,target_date,is_completed").eq("user_id", user()["id"]).order("target_date").execute().data
        categories_rows = client.table("expense_categories").select("id,name,color").eq("user_id", user()["id"]).order("name").execute().data
        category_names = {str(row["id"]): row["name"] for row in categories_rows}
        for expense in expenses:
            expense["category_name"] = category_names.get(str(expense.get("category_id")), "Uncategorized")
    except RuntimeError as exc:
        flash(str(exc), "error")
        return redirect(url_for("login"))
    except Exception:
        app.logger.exception("Unable to load dashboard data")
        flash("Your data is temporarily unavailable. Please try again shortly.", "error")
        income, expenses, plans, categories_rows = [], [], [], []
    # PostgREST may decode numeric columns as strings or floats; normalize before arithmetic.
    total_income = sum((Decimal(str(r["amount"])) for r in income), Decimal("0"))
    total_expenses = sum((Decimal(str(r["cost"])) for r in expenses), Decimal("0"))
    net_profit = total_income - total_expenses
    upcoming_plans, plans_total = summarize_plans(plans, net_profit)
    return render_template("dashboard.html", username=user()["username"], income_rows=income, expense_rows=expenses, plan_rows=plans, categories=categories_rows, net_profit=net_profit, upcoming_plans=upcoming_plans, plans_total=plans_total)


def summarize_plans(plans, net_balance, limit=4):
    """
    Build the data the dashboard overview needs for Future Plans:
    the total planned amount, and the nearest few plans with days left and
    how much of each goal the current net balance would cover on its own.
    (Each goal is compared against the whole balance independently — the
    balance isn't split between goals.)
    """
    today = date.today()
    summarized = []
    plans_total = Decimal("0")
    for plan in plans:
        try:
            target = Decimal(str(plan["target_amount"]))
        except (InvalidOperation, TypeError, KeyError):
            continue
        if plan.get("is_completed", False):
            continue
        plans_total += target
        try:
            days_left = (date.fromisoformat(str(plan["target_date"])) - today).days
        except (ValueError, TypeError, KeyError):
            days_left = None
        if target > 0 and net_balance > 0:
            coverage = min(int(net_balance / target * 100), 100)
        else:
            coverage = 0
        summarized.append({
            "id": plan.get("id"),
            "goal": plan.get("goal"),
            "target_amount": target,
            "target_date": plan.get("target_date"),
            "days_left": days_left,
            "coverage": coverage,
        })
    # Upcoming plans first (soonest on top), overdue or undated ones after.
    summarized.sort(key=lambda p: (p["days_left"] is None or p["days_left"] < 0, p["days_left"] if p["days_left"] is not None else 0))
    return summarized[:limit], plans_total


def amount(value):
    try:
        n = Decimal(value)
        if n <= 0: raise InvalidOperation
        return n
    except (InvalidOperation, TypeError): raise ValueError


@app.post("/add_income")
@required
def add_income():
    try:
        data_client().table("income").insert({"user_id": user()["id"], "source": request.form.get("source", "").strip(), "amount": str(amount(request.form.get("amount"))), "date": request.form.get("date")}).execute()
        flash("Income added successfully!", "success")
    except RuntimeError as exc:
        flash(str(exc), "error")
        return redirect(url_for("login"))
    except Exception:
        flash("Income could not be saved. Check the amount and date.", "error")
    return redirect(url_for("home"))


@app.post("/add_expense")
@required
def add_expense():
    try:
        client = data_client()
        category_text = request.form.get("category_id", "").strip()
        category_id = int(category_text) if category_text else None
        if category_id is not None:
            owned = client.table("expense_categories").select("id").eq("id", category_id).eq("user_id", user()["id"]).execute().data
            if not owned:
                raise ValueError("Invalid category.")
        payload = {"user_id": user()["id"], "item": request.form.get("item", "").strip(), "cost": str(amount(request.form.get("cost"))), "date": request.form.get("date"), "category_id": category_id}
        client.table("expenses").insert(payload).execute()
        flash("Expense added successfully!", "success")
    except RuntimeError as exc:
        flash(str(exc), "error")
        return redirect(url_for("login"))
    except Exception:
        flash("Expense could not be saved. Check the amount and date.", "error")
    return redirect(url_for("home"))


@app.post("/add_plan")
@required
def add_plan():
    try:
        data_client().table("plans").insert({"user_id": user()["id"], "goal": request.form.get("goal", "").strip(), "target_amount": str(amount(request.form.get("target_amount"))), "target_date": request.form.get("target_date")}).execute()
        flash("Plan added successfully!", "success")
    except RuntimeError as exc:
        flash(str(exc), "error")
        return redirect(url_for("login"))
    except Exception:
        flash("Plan could not be saved. Check the amount and date.", "error")
    return redirect(url_for("home"))


@app.post("/toggle_plan/<int:plan_id>")
@required
def toggle_plan(plan_id):
    completed = request.form.get("completed") == "true"
    try:
        data_client().table("plans").update({"is_completed": completed}).eq("id", plan_id).eq("user_id", user()["id"]).execute()
        flash("Goal marked as accomplished!" if completed else "Goal moved back to in progress.", "success")
    except RuntimeError as exc:
        flash(str(exc), "error")
        return redirect(url_for("login"))
    except Exception:
        app.logger.exception("Unable to update completion status for plan %s", plan_id)
        flash("The goal status could not be updated. Please try again.", "error")
    return redirect(url_for("home"))


@app.post("/edit/<table_name>/<int:entry_id>")
@required
def edit_entry(table_name, entry_id):
    if table_name not in {"income", "expenses", "plans"}:
        return redirect(url_for("home"))
    try:
        if table_name == "income":
            payload = {
                "source": request.form.get("source", "").strip(),
                "amount": str(amount(request.form.get("amount"))),
                "date": request.form.get("date"),
            }
        elif table_name == "expenses":
            payload = {
                "item": request.form.get("item", "").strip(),
                "cost": str(amount(request.form.get("cost"))),
                "date": request.form.get("date"),
            }
        else:
            payload = {
                "goal": request.form.get("goal", "").strip(),
                "target_amount": str(amount(request.form.get("target_amount"))),
                "target_date": request.form.get("target_date"),
            }
        data_client().table(table_name).update(payload).eq("id", entry_id).eq("user_id", user()["id"]).execute()
    except RuntimeError as exc:
        flash(str(exc), "error")
        return redirect(url_for("login"))
    except Exception:
        flash("The entry could not be updated. Check the amount and date.", "error")
    return redirect(url_for("home"))


@app.post("/delete/<table_name>/<int:entry_id>")
@required
def delete_entry(table_name, entry_id):
    if table_name in {"income", "expenses", "plans"}:
        try:
            data_client().table(table_name).delete().eq("id", entry_id).eq("user_id", user()["id"]).execute()
        except RuntimeError as exc:
            flash(str(exc), "error")
            return redirect(url_for("login"))
        except Exception:
            app.logger.exception("Unable to delete %s entry %s", table_name, entry_id)
            flash("The entry could not be deleted right now. Please try again.", "error")
    return redirect(url_for("home"))



def valid_iso_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("Enter a valid date.")


def report_data(client, start_date, end_date):
    """Load only the signed-in user's records for a selected reporting period."""
    uid = user()["id"]
    income_rows = (
        client.table("income").select("source,amount,date")
        .eq("user_id", uid).gte("date", start_date).lte("date", end_date)
        .order("date").execute().data
    )
    expense_rows = (
        client.table("expenses").select("item,cost,date,category_id")
        .eq("user_id", uid).gte("date", start_date).lte("date", end_date)
        .order("date").execute().data
    )
    categories = client.table("expense_categories").select("id,name,color").eq("user_id", uid).execute().data
    category_map = {str(row["id"]): row for row in categories}
    for row in expense_rows:
        category = category_map.get(str(row.get("category_id")))
        row["category_name"] = category["name"] if category else "Uncategorized"
        row["category_color"] = category["color"] if category else "#64748b"
    total_income = sum((Decimal(str(row["amount"])) for row in income_rows), Decimal("0"))
    total_expenses = sum((Decimal(str(row["cost"])) for row in expense_rows), Decimal("0"))
    return income_rows, expense_rows, categories, total_income, total_expenses


@app.route("/categories", methods=["GET", "POST"])
@required
def categories():
    try:
        client = data_client()
    except RuntimeError as exc:
        flash(str(exc), "error")
        return redirect(url_for("login"))
    uid = user()["id"]
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        color = request.form.get("color", "#64748b").strip()
        if not name:
            flash("Enter a category name.", "error")
        elif len(name) > 40:
            flash("Category names must be 40 characters or fewer.", "error")
        elif not (len(color) == 7 and color.startswith("#")):
            flash("Choose a valid category color.", "error")
        else:
            try:
                client.table("expense_categories").insert({"user_id": uid, "name": name, "color": color}).execute()
                flash("Expense category created.", "success")
            except Exception:
                flash("That category may already exist. Choose a different name.", "error")
        return redirect(url_for("categories"))
    rows = client.table("expense_categories").select("id,name,color").eq("user_id", uid).order("name").execute().data
    return render_template("categories.html", username=user()["username"], categories=rows)


@app.post("/categories/<int:category_id>/delete")
@required
def delete_category(category_id):
    try:
        data_client().table("expense_categories").delete().eq("id", category_id).eq("user_id", user()["id"]).execute()
        flash("Category removed. Existing expenses remain, but are now uncategorized.", "success")
    except Exception:
        flash("The category could not be removed.", "error")
    return redirect(url_for("categories"))


@app.route("/budgets", methods=["GET", "POST"])
@required
def budgets():
    try:
        client = data_client()
    except RuntimeError as exc:
        flash(str(exc), "error")
        return redirect(url_for("login"))
    uid = user()["id"]
    if request.method == "POST":
        month_text = request.form.get("month", "")
        category_text = request.form.get("category_id", "").strip()
        try:
            month_value = date.fromisoformat(month_text + "-01")
            budget_amount = amount(request.form.get("amount", ""))
            category_id = int(category_text) if category_text else None
            if category_id is not None:
                owned = client.table("expense_categories").select("id").eq("id", category_id).eq("user_id", uid).execute().data
                if not owned:
                    raise ValueError("Choose one of your own categories.")
            existing_query = client.table("monthly_budgets").select("id").eq("user_id", uid).eq("month", month_value.isoformat())
            if category_id is None:
                existing = existing_query.is_("category_id", "null").execute().data
            else:
                existing = existing_query.eq("category_id", category_id).execute().data
            payload = {"user_id": uid, "category_id": category_id, "month": month_value.isoformat(), "amount": str(budget_amount)}
            if existing:
                client.table("monthly_budgets").update(payload).eq("id", existing[0]["id"]).eq("user_id", uid).execute()
            else:
                client.table("monthly_budgets").insert(payload).execute()
            flash("Monthly budget saved.", "success")
        except Exception:
            flash("Budget not saved. Check the month, category and amount.", "error")
        return redirect(url_for("budgets", month=month_text))
    month_text = request.args.get("month") or date.today().strftime("%Y-%m")
    try:
        month_value = date.fromisoformat(month_text + "-01")
    except ValueError:
        month_value = date.today().replace(day=1)
        month_text = month_value.strftime("%Y-%m")
    month_end = date(month_value.year, month_value.month, calendar.monthrange(month_value.year, month_value.month)[1])
    categories_rows = client.table("expense_categories").select("id,name,color").eq("user_id", uid).order("name").execute().data
    budget_rows = client.table("monthly_budgets").select("id,category_id,amount,month").eq("user_id", uid).eq("month", month_value.isoformat()).execute().data
    expense_rows = client.table("expenses").select("cost,category_id").eq("user_id", uid).gte("date", month_value.isoformat()).lte("date", month_end.isoformat()).execute().data
    category_map = {row["id"]: row["name"] for row in categories_rows}
    spent_by_category = defaultdict(Decimal)
    for row in expense_rows:
        spent_by_category[row.get("category_id")] += Decimal(str(row["cost"]))
    budget_view = []
    for row in budget_rows:
        if row.get("category_id") is None:
            spent = sum(spent_by_category.values(), Decimal("0"))
        else:
            spent = spent_by_category[row["category_id"]]
        limit = Decimal(str(row["amount"]))
        budget_view.append({
            "id": row["id"],
            "name": category_map.get(row.get("category_id"), "Overall budget" if row.get("category_id") is None else "Removed category"),
            "amount": limit,
            "spent": spent,
            "remaining": limit - spent,
            "percent": min(int(spent / limit * 100), 100) if limit else 0,
        })
    return render_template("budgets.html", username=user()["username"], month=month_text, categories=categories_rows, budgets=budget_view)


@app.route("/reports")
@required
def reports():
    try:
        client = data_client()
    except RuntimeError as exc:
        flash(str(exc), "error")
        return redirect(url_for("login"))
    today = date.today()
    start_text = request.args.get("start") or today.replace(day=1).isoformat()
    end_text = request.args.get("end") or today.isoformat()
    try:
        start_date = valid_iso_date(start_text)
        end_date = valid_iso_date(end_text)
        if start_date > end_date:
            raise ValueError("Start date must be before end date.")
        income_rows, expense_rows, categories_rows, total_income, total_expenses = report_data(client, start_text, end_text)
    except Exception:
        flash("Choose a valid reporting date range.", "error")
        return redirect(url_for("reports"))
    monthly = defaultdict(lambda: {"income": Decimal("0"), "expenses": Decimal("0")})
    by_category = defaultdict(Decimal)
    for row in income_rows:
        monthly[str(row["date"])[:7]]["income"] += Decimal(str(row["amount"]))
    for row in expense_rows:
        monthly[str(row["date"])[:7]]["expenses"] += Decimal(str(row["cost"]))
        by_category[row["category_name"]] += Decimal(str(row["cost"]))
    months = sorted(monthly)
    chart_data = {
        "labels": months,
        "income": [float(monthly[key]["income"]) for key in months],
        "expenses": [float(monthly[key]["expenses"]) for key in months],
        "categoryLabels": list(by_category.keys()),
        "categoryValues": [float(value) for value in by_category.values()],
    }
    return render_template(
        "reports.html", username=user()["username"], start=start_text, end=end_text,
        income_rows=income_rows, expense_rows=expense_rows, total_income=total_income,
        total_expenses=total_expenses, net=total_income-total_expenses, chart_data=chart_data
    )


@app.get("/reports/export/<file_format>")
@required
def export_report(file_format):
    if file_format not in {"xlsx", "pdf"}:
        return redirect(url_for("reports"))
    start_text = request.args.get("start", "")
    end_text = request.args.get("end", "")
    try:
        valid_iso_date(start_text)
        valid_iso_date(end_text)
        if start_text > end_text:
            raise ValueError
        income_rows, expense_rows, categories_rows, total_income, total_expenses = report_data(data_client(), start_text, end_text)
    except Exception:
        flash("Choose a valid date range before exporting.", "error")
        return redirect(url_for("reports"))
    output = io.BytesIO()
    if file_format == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Finance Report"
        sheet.append(["Type", "Date", "Description", "Category", "Amount"])
        for row in income_rows:
            sheet.append(["Income", str(row["date"]), row["source"], "", float(row["amount"])])
        for row in expense_rows:
            sheet.append(["Expense", str(row["date"]), row["item"], row["category_name"], float(row["cost"])])
        sheet.append(["", "", "", "Total income", float(total_income)])
        sheet.append(["", "", "", "Total expenses", float(total_expenses)])
        sheet.append(["", "", "", "Net balance", float(total_income-total_expenses)])
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        sheet.column_dimensions["A"].width = 14
        sheet.column_dimensions["B"].width = 14
        sheet.column_dimensions["C"].width = 32
        sheet.column_dimensions["D"].width = 22
        sheet.column_dimensions["E"].width = 16
        workbook.save(output)
        mimetype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = "finance-report.xlsx"
    else:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
        from reportlab.lib.styles import getSampleStyleSheet
        document = SimpleDocTemplate(output, pagesize=A4)
        styles = getSampleStyleSheet()
        rows = [["Type", "Date", "Description", "Category", "Amount"]]
        for row in income_rows:
            rows.append(["Income", str(row["date"]), row["source"], "", f'{Decimal(str(row["amount"])):,.2f}'])
        for row in expense_rows:
            rows.append(["Expense", str(row["date"]), row["item"], row["category_name"], f'{Decimal(str(row["cost"])):,.2f}'])
        rows.extend([["", "", "", "Total income", f"{total_income:,.2f}"], ["", "", "", "Total expenses", f"{total_expenses:,.2f}"], ["", "", "", "Net balance", f"{total_income-total_expenses:,.2f}"]])
        story = [Paragraph("Finance Tracker Report", styles["Title"]), Paragraph(f"Period: {start_text} to {end_text}", styles["Normal"]), Spacer(1, 14)]
        table = Table(rows, repeatRows=1, colWidths=[48, 60, 150, 90, 75])
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243244")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc")),
            ("FONTSIZE", (0, 0), (-1, -1), 7),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story.append(table)
        document.build(story)
        mimetype = "application/pdf"
        filename = "finance-report.pdf"
    output.seek(0)
    return send_file(output, mimetype=mimetype, as_attachment=True, download_name=filename)



if __name__ == "__main__": app.run(debug=os.environ.get("FLASK_DEBUG") == "1")