import os
import json
from datetime import datetime

from flask import Flask, request, render_template, redirect, url_for, flash, jsonify
from markupsafe import escape

from supabase import create_client
from dotenv import load_dotenv

# Logging
import logging
from logging.handlers import RotatingFileHandler

# Load environment variables
load_dotenv()

# Initialize Flask app
app = Flask(__name__, static_folder='static', template_folder='templates')

# Configure app secret key for sessions
app.secret_key = os.getenv('FLASK_SECRET_KEY', os.urandom(24))

# Configure logging
def setup_logging(app):
    os.makedirs('logs', exist_ok=True)
    file_handler = RotatingFileHandler(
        'logs/app.log', 
        maxBytes=10240, 
        backupCount=10
    )
    file_handler.setFormatter(logging.Formatter(
        '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'
    ))
    file_handler.setLevel(logging.INFO)
    app.logger.addHandler(file_handler)
    app.logger.setLevel(logging.INFO)

# Initialize Supabase client with error handling
def init_supabase():
    try:
        supabase_url = os.getenv("SUPABASE_URL")
        supabase_key = os.getenv("SUPABASE_KEY")
        if not supabase_url or not supabase_key:
            raise ValueError("Supabase URL or key is missing")
        return create_client(supabase_url, supabase_key)
    except Exception as e:
        logging.error(f"Supabase initialization error: {e}")
        raise

# Initialize Supabase
try:
    supabase = init_supabase()
except Exception as e:
    print(f"Fatal error initializing Supabase: {e}")
    supabase = None

def load_json_categories():
    qjson_folder = 'qjson'
    categories = {}
    if not os.path.exists(qjson_folder):
        app.logger.warning(f"qjson folder not found at {qjson_folder}")
        return {"Evaluation_Settings.json": ["Open Response Form"]}
    
    try:
        json_files = sorted([f for f in os.listdir(qjson_folder) if f.endswith('.json')])
        for json_file in json_files:
            category_name = json_file
            try:
                with open(os.path.join(qjson_folder, json_file), 'r', encoding='utf-8') as file:
                    data = json.load(file)
                    labels = []
                    if isinstance(data, dict):
                        labels = [str(value).strip() for value in data.values() if value and str(value).strip()]
                    elif isinstance(data, list):
                        labels = [str(item).strip() for item in data if item and str(item).strip()]
                    else:
                        labels = [str(data).strip()] if data and str(data).strip() else []
                    # Deduplicate while preserving order
                    labels = list(dict.fromkeys(labels))
                    categories[category_name] = labels or ["No items found"]
            except (json.JSONDecodeError, IOError) as e:
                app.logger.error(f"Error reading {json_file}: {e}")
                categories[category_name] = [f"Error loading {json_file}"]
    except OSError as e:
        app.logger.error(f"Error accessing qjson folder: {e}")
        return {"Evaluation_Settings.json": ["Open Response Form"]}
    return categories if categories else {"Evaluation_Settings.json": ["Open Response Form"]}

def fetch_response_history(categories):
    if not supabase:
        app.logger.error("Supabase client not initialized")
        return {}
    response_history = {}
    for file_name, labels in categories.items():
        response_history[file_name] = {}
        table_name = file_name
        try:
            result = supabase.table(table_name).select("*").order("created_at", desc=True).limit(100).execute()
            if result.data:
                for row in result.data:
                    question = str(row.get('question', '')).strip()
                    if question in labels:
                        if question not in response_history[file_name]:
                            response_history[file_name][question] = []
                        response_history[file_name][question].append({
                            "id": row.get('id'),
                            "text": escape(row.get('response', ''))
                        })
        except Exception as e:
            app.logger.error(f"Error fetching from Supabase for {table_name}: {e}")
            for label in labels:
                response_history[file_name][label] = []
    return response_history

@app.route("/", methods=["GET"])
def root():
    return redirect(url_for("index"))

@app.route("/form", methods=["GET"])
def index():
    categories = load_json_categories()
    response_history = fetch_response_history(categories)
    all_labels = []
    for category_labels in categories.values():
        all_labels.extend(category_labels)
    return render_template("form.html", 
                         button_labels=all_labels, 
                         categories=categories,
                         response_history=response_history, 
                         modal_index=1)

@app.route("/submit", methods=["POST"])
def submit():
    category = request.form.get("category", "").strip()
    label = request.form.get("label", "").strip()
    user_input = request.form.get("user_input", "").strip()
    
    validation_errors = []
    categories = load_json_categories()
    all_labels = []
    for category_labels in categories.values():
        all_labels.extend(category_labels)

    def normalize_text(value: str) -> str:
        return " ".join(value.split()).strip().lower()

    # Resolve category (exact or case-insensitive match)
    resolved_category_key = None
    if category in categories:
        resolved_category_key = category
    else:
        category_lower = category.lower()
        for key in categories.keys():
            if key.lower() == category_lower:
                resolved_category_key = key
                break
    
    if not category or not resolved_category_key:
        validation_errors.append("Invalid category selected")
    # Resolve label within the chosen category using normalized comparison
    resolved_label_value = None
    if resolved_category_key:
        normalized_label_to_original = {normalize_text(lbl): lbl for lbl in categories.get(resolved_category_key, [])}
        normalized_submitted_label = normalize_text(label)
        if normalized_submitted_label in normalized_label_to_original:
            resolved_label_value = normalized_label_to_original[normalized_submitted_label]
        else:
            validation_errors.append("Invalid label selected for the chosen category")
    if not user_input:
        validation_errors.append("Response cannot be empty")
    elif len(user_input) > 5000:
        validation_errors.append("Response is too long (max 5000 characters)")
    
    if validation_errors:
        app.logger.info(
            "Validation failed on submit: content_type=%s, category=%s, label=%s, input_len=%s, errors=%s",
            request.content_type,
            category,
            label,
            len(user_input) if user_input else 0,
            validation_errors,
        )
        # If AJAX request, return JSON errors; else render template with errors
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({"errors": validation_errors}), 400
        response_history = fetch_response_history(categories)
        return render_template("form.html", 
                             button_labels=all_labels,
                             categories=categories,
                             response_history=response_history,
                             modal_index=1,
                             errors=validation_errors), 400
    
    insert_data = {
        "question": resolved_label_value or label,
        "response": user_input,
    }
    
    try:
        if not supabase:
            raise RuntimeError("Supabase client not initialized")
        result = supabase.table(resolved_category_key).insert(insert_data).execute()
        app.logger.info(f"Successful submission: category={resolved_category_key}, label={resolved_label_value or label}")
    except Exception as e:
        app.logger.error(f"Supabase insertion error: {str(e)}", exc_info=True)
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({"errors": ["Submission failed"]}), 500
        response_history = fetch_response_history(categories)
        return render_template("form.html", 
                             button_labels=all_labels,
                             categories=categories,
                             response_history=response_history,
                             modal_index=1,
                             errors=["Submission failed"]), 500
    
    # If AJAX request, return JSON success; else flash and redirect
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({"message": "success"}), 200
    flash("Your response was successfully submitted!", "success")
    return redirect(url_for('index'))

@app.errorhandler(404)
def not_found_error(error):
    return render_template('404.html'), 404

@app.errorhandler(500)
def internal_error(error):
    app.logger.error('Server Error: %s', str(error))
    return render_template('500.html'), 500

setup_logging(app)

if __name__ == "__main__":
    app.run(debug=True)