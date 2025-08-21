import os
import json
from datetime import datetime

from setproctitle import logger

from flask import Flask, request, render_template, redirect, url_for, flash
from flask_wtf.csrf import CSRFProtect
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

# Configure app secret key for CSRF and sessions
app.secret_key = os.getenv('FLASK_SECRET_KEY', os.urandom(24))

# Initialize CSRF protection
csrf = CSRFProtect(app)

# Configure logging
def setup_logging(app):
    # Ensure logs directory exists
    os.makedirs('logs', exist_ok=True)
    
    # Create a file handler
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
    """Load all JSON files from qjson folder and extract their contents as labels"""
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
                        labels = [str(value) for value in data.values() if value and str(value).strip()]
                    elif isinstance(data, list):
                        labels = [str(item) for item in data if item and str(item).strip()]
                    else:
                        labels = [str(data)] if data else []
                    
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
    """Fetch response history from Supabase for all categories"""
    if not supabase:
        app.logger.error("Supabase client not initialized")
        return {}

    response_history = {}
    for file_name, labels in categories.items():
        response_history[file_name] = {}
        table_name = file_name
        try:
            # Fetch only recent responses, limit to 100 to prevent performance issues
            result = supabase.table(table_name).select("*").order("created_at", desc=True).limit(100).execute()
            
            if result.data:
                for row in result.data:
                    question = row.get('question', '')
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
@csrf.exempt  # Remove this in production, only for demonstration
def submit():
    # Sanitize and validate inputs
    category = request.form.get("category", "").strip()
    label = request.form.get("label", "").strip()
    user_input = request.form.get("user_input", "").strip()
    
    # Comprehensive input validation
    validation_errors = []
    
    # Validate against allowed categories and labels
    categories = load_json_categories()
    all_labels = []
    for category_labels in categories.values():
        all_labels.extend(category_labels)
    
    # Category validation
    if not category or category not in categories:
        validation_errors.append("Invalid category selected")
    print(category, label, user_input)  # Debugging output
    # Label validation
    if not label or label not in all_labels:
        validation_errors.append("Invalid label selected")
    
    # User input validation
    if not user_input:
        validation_errors.append("Response cannot be empty")
    elif len(user_input) > 5000:
        validation_errors.append("Response is too long (max 5000 characters)")
    print(validation_errors)  # Debugging output
    # If there are validation errors, return to form

    logger.info(f"Validation errors: {validation_errors}")
    # If there are validation errors, return to form with errors
    
    if validation_errors:
        response_history = fetch_response_history(categories)
        return render_template("form.html", 
                               button_labels=all_labels,
                               categories=categories,
                               response_history=response_history,
                               modal_index=1,
                               errors=validation_errors)
    insert_data = {
        "question": label,
        "response": user_input,
        "category": category,
        "created_at": datetime.utcnow().isoformat(),
        # Remove user_id for now since current_user is not defined
        # "user_id": current_user.id if current_user.is_authenticated else None
    }
    
    # Use a try-except block with specific error handling
    try:
        # Insert the data
        result = supabase.table(category).insert(insert_data).execute()
        
        # Log the successful submission
        app.logger.info(f"Successful submission: category={category}, label={label}")
    
    except Exception as e:
        # Detailed logging
        app.logger.error(f"Supabase insertion error: {str(e)}", exc_info=True)
        
        # Error handling based on error type
        response_history = fetch_response_history(categories)
        return render_template("form.html", 
                               button_labels=all_labels,
                               categories=categories,
                               response_history=response_history,
                               modal_index=1,
                               error="Submission failed"), 500

     Success redirect with flash message
    flash("Your response was successfully submitted!", "success")
    return redirect(url_for('index'))

# Add error handlers
@app.errorhandler(404)
def not_found_error(error):
    return render_template('404.html'), 404

@app.errorhandler(500)
def internal_error(error):
    app.logger.error('Server Error: %s', str(error))
    return render_template('500.html'), 500

# Setup logging
setup_logging(app)

if __name__ == "__main__":
    app.run(debug=True)  # Set to False in production