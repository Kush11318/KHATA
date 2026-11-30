import os
import sys
import io
import re

# Enable HEIC image format support natively
try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

# Force stdout/stderr to UTF-8 on Windows to prevent charmap codec errors with unicode characters
if sys.stdout is not None:
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except AttributeError:
        pass
if sys.stderr is not None:
    try:
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except AttributeError:
        pass

from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from datetime import datetime, date, timedelta
from config import Config
from extensions import db
from models import Seller, Customer, Product, ProductBatch, Invoice, InvoiceItem, Activity, ChatMessage
from decimal import Decimal
from sqlalchemy import or_, and_, func, distinct, desc
import decimal
import ai_service

app = Flask(__name__)
app.config.from_object(Config)

# Initialize database
db.init_app(app)

import cloudinary
import cloudinary.uploader
from PIL import Image, ImageEnhance, ImageOps
import io

cloudinary_configured = False
if os.environ.get("CLOUDINARY_URL") or (
    os.environ.get("CLOUDINARY_CLOUD_NAME") and
    os.environ.get("CLOUDINARY_API_KEY") and
    os.environ.get("CLOUDINARY_API_SECRET")
):
    try:
        cloudinary.config(
            cloud_name=os.environ.get("CLOUDINARY_CLOUD_NAME"),
            api_key=os.environ.get("CLOUDINARY_API_KEY"),
            api_secret=os.environ.get("CLOUDINARY_API_SECRET"),
            secure=True
        )
        cloudinary_configured = True
        print("Cloudinary configured successfully!")
    except Exception as e:
        print(f"Error configuring Cloudinary: {e}")

def compress_image_bytes(image_bytes, max_dim=1600, quality=75):
    """Resizes the image if its dimensions exceed max_dim and compresses it with JPEG format at given quality"""
    try:
        img = Image.open(io.BytesIO(image_bytes))
        width, height = img.size
        
        # Check if resize is needed
        if width > max_dim or height > max_dim:
            if width > height:
                new_width = max_dim
                new_height = int(height * (max_dim / width))
            else:
                new_height = max_dim
                new_width = int(width * (max_dim / height))
            print(f"Resizing original image from {width}x{height} to {new_width}x{new_height}")
            try:
                resample_filter = Image.Resampling.LANCZOS
            except AttributeError:
                resample_filter = Image.ANTIALIAS
            img = img.resize((new_width, new_height), resample_filter)
            
        out_io = io.BytesIO()
        # Convert RGBA to RGB for JPEG format compatibility
        if img.mode in ('RGBA', 'LA'):
            background = Image.new('RGB', img.size, (255, 255, 255))
            background.paste(img, mask=img.split()[-1]) # Use alpha channel as mask
            img = background
        elif img.mode != 'RGB':
            img = img.convert('RGB')
            
        img.save(out_io, format='JPEG', quality=quality, optimize=True)
        return out_io.getvalue()
    except Exception as e:
        print(f"Error compressing image: {e}")
        return image_bytes

def get_high_contrast_bytes(image_bytes, max_dim=1600, quality=75):
    """Processes image bytes to create a compressed, high-contrast, scanned-like document image in bytes"""
    try:
        img = Image.open(io.BytesIO(image_bytes))
        width, height = img.size
        
        # Downscale if needed
        if width > max_dim or height > max_dim:
            if width > height:
                new_width = max_dim
                new_height = int(height * (max_dim / width))
            else:
                new_height = max_dim
                new_width = int(width * (max_dim / height))
            print(f"Resizing high contrast image from {width}x{height} to {new_width}x{new_height}")
            try:
                resample_filter = Image.Resampling.LANCZOS
            except AttributeError:
                resample_filter = Image.ANTIALIAS
            img = img.resize((new_width, new_height), resample_filter)
            
        # Convert to grayscale
        gray_img = ImageOps.grayscale(img)
        # Enhance contrast
        enhancer = ImageEnhance.Contrast(gray_img)
        high_contrast_img = enhancer.enhance(2.5) # Strong contrast increase for document look
        # Enhance sharpness
        sharpness_enhancer = ImageEnhance.Sharpness(high_contrast_img)
        sharper_img = sharpness_enhancer.enhance(1.5)
        
        # Save to bytes with compression
        out_io = io.BytesIO()
        sharper_img.save(out_io, format='JPEG', quality=quality, optimize=True)
        return out_io.getvalue()
    except Exception as e:
        print(f"Error in high contrast generation: {e}")
        return None


def save_file_locally(file_bytes, filename, folder='bills'):
    upload_folder = os.path.join(app.static_folder, 'uploads', folder)
    if not os.path.exists(upload_folder):
        os.makedirs(upload_folder)
    filepath = os.path.join(upload_folder, filename)
    with open(filepath, 'wb') as f:
        f.write(file_bytes)
    return f"uploads/{folder}/{filename}"

def delete_file_from_storage(file_url):
    """Deletes a file from Cloudinary storage or local storage depending on its path/URL to save space"""
    if not file_url:
        return
        
    if "cloudinary" not in file_url:
        try:
            cleaned_path = file_url.lstrip('/')
            if not cleaned_path.startswith('static/'):
                cleaned_path = os.path.join('static', cleaned_path)
            local_path = os.path.join(app.root_path, cleaned_path)
            if os.path.exists(local_path):
                print(f"Deleting local file from storage: {local_path}")
                os.remove(local_path)
        except Exception as le:
            print(f"Failed to delete local file: {le}")
        return

    try:
        import cloudinary
        import cloudinary.uploader
        
        if '/upload/' in file_url:
            parts = file_url.split('/upload/')
            after_upload = parts[1]
            sub_parts = after_upload.split('/')
            if len(sub_parts) > 1 and sub_parts[0].startswith('v') and sub_parts[0][1:].isdigit():
                public_id_with_ext = "/".join(sub_parts[1:])
            else:
                public_id_with_ext = after_upload
                
            public_id = os.path.splitext(public_id_with_ext)[0]
            ext = os.path.splitext(file_url)[1].lower()
            
            print(f"Deleting public_id '{public_id}' from Cloudinary...")
            res = cloudinary.uploader.destroy(public_id, resource_type="image")
            print(f"Cloudinary destroy (image) result: {res}")
            
            if ext == '.pdf' or res.get('result') == 'not found':
                res_raw = cloudinary.uploader.destroy(public_id, resource_type="raw")
                print(f"Cloudinary destroy (raw) result: {res_raw}")
    except Exception as e:
        print(f"Error deleting file from Cloudinary: {e}")

# Helper utilities


def migrate_database():
    """Add missing columns to existing database tables"""
    from sqlalchemy import inspect, text
    from sqlalchemy.exc import OperationalError, ProgrammingError
    
    try:
        with app.app_context():
            # Check if invoice/invoices table exists
            inspector = inspect(db.engine)
            tables = inspector.get_table_names()
            invoice_table = 'invoice' if 'invoice' in tables else ('invoices' if 'invoices' in tables else None)
            if invoice_table:
                # Get existing columns
                columns = [col['name'] for col in inspector.get_columns(invoice_table)]
                
                # Add due_date column if it doesn't exist
                if 'due_date' not in columns:
                    print(f"Adding due_date column to {invoice_table} table...")
                    try:
                        db.session.execute(text(f"ALTER TABLE {invoice_table} ADD COLUMN due_date DATE NULL"))
                        db.session.commit()
                        print("Migration completed: due_date column added successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("due_date column already exists, skipping migration.")
                        else:
                            print(f"Error adding due_date column: {e}")
                            db.session.rollback()
                else:
                    print("due_date column already exists, no migration needed.")
                
                # Add is_bill column if it doesn't exist
                if 'is_bill' not in columns:
                    print(f"Adding is_bill column to {invoice_table} table...")
                    try:
                        db.session.execute(text(f"ALTER TABLE {invoice_table} ADD COLUMN is_bill BOOLEAN NOT NULL DEFAULT FALSE"))
                        db.session.commit()
                        print("Migration completed: is_bill column added successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("is_bill column already exists, skipping migration.")
                        else:
                            print(f"Error adding is_bill column: {e}")
                            db.session.rollback()
                else:
                    print("is_bill column already exists, no migration needed.")

                # Add accommodate_in_metrics column if it doesn't exist
                if 'accommodate_in_metrics' not in columns:
                    print(f"Adding accommodate_in_metrics column to {invoice_table} table...")
                    try:
                        db.session.execute(text(f"ALTER TABLE {invoice_table} ADD COLUMN accommodate_in_metrics BOOLEAN NOT NULL DEFAULT TRUE"))
                        db.session.commit()
                        print("Migration completed: accommodate_in_metrics column added successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("accommodate_in_metrics column already exists, skipping migration.")
                        else:
                            print(f"Error adding accommodate_in_metrics column: {e}")
                            db.session.rollback()
                else:
                    print("accommodate_in_metrics column already exists, no migration needed.")

                # Add original_file column if it doesn't exist
                if 'original_file' not in columns:
                    print(f"Adding original_file column to {invoice_table} table...")
                    try:
                        db.session.execute(text(f"ALTER TABLE {invoice_table} ADD COLUMN original_file VARCHAR(255) NULL"))
                        db.session.commit()
                        print("Migration completed: original_file column added successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("original_file column already exists, skipping migration.")
                        else:
                            print(f"Error adding original_file column: {e}")
                            db.session.rollback()
                else:
                    print("original_file column already exists, no migration needed.")

                # Add processed_file column if it doesn't exist
                if 'processed_file' not in columns:
                    print(f"Adding processed_file column to {invoice_table} table...")
                    try:
                        db.session.execute(text(f"ALTER TABLE {invoice_table} ADD COLUMN processed_file VARCHAR(255) NULL"))
                        db.session.commit()
                        print("Migration completed: processed_file column added successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("processed_file column already exists, skipping migration.")
                        else:
                            print(f"Error adding processed_file column: {e}")
                            db.session.rollback()
                else:
                    print("processed_file column already exists, no migration needed.")

                # Add bill_buyer_name column if it doesn't exist
                if 'bill_buyer_name' not in columns:
                    print(f"Adding bill_buyer_name column to {invoice_table} table...")
                    try:
                        db.session.execute(text(f"ALTER TABLE {invoice_table} ADD COLUMN bill_buyer_name VARCHAR(100) NULL"))
                        db.session.commit()
                        print("Migration completed: bill_buyer_name column added successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("bill_buyer_name column already exists, skipping migration.")
                        else:
                            print(f"Error adding bill_buyer_name column: {e}")
                            db.session.rollback()
                else:
                    print("bill_buyer_name column already exists, no migration needed.")
                
                # Add notes column if it doesn't exist
                if 'notes' not in columns:
                    print(f"Adding notes column to {invoice_table} table...")
                    try:
                        db.session.execute(text(f"ALTER TABLE {invoice_table} ADD COLUMN notes TEXT NULL"))
                        db.session.commit()
                        print("Migration completed: notes column added successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("notes column already exists, skipping migration.")
                        else:
                            print(f"Error adding notes column: {e}")
                            db.session.rollback()
                else:
                    print("notes column already exists, no migration needed.")


            else:
                print("Invoice table does not exist yet. It will be created by db.create_all()")
            
            # Check if customer/customers table exists and add s_id column if needed
            customer_table = 'customer' if 'customer' in tables else ('customers' if 'customers' in tables else None)
            if customer_table:
                customer_columns = [col['name'] for col in inspector.get_columns(customer_table)]
                if 's_id' not in customer_columns:
                    print(f"Adding s_id column to {customer_table} table...")
                    try:
                        db.session.execute(text(f"ALTER TABLE {customer_table} ADD COLUMN s_id VARCHAR(10) NULL"))
                        db.session.execute(text(f"ALTER TABLE {customer_table} ADD CONSTRAINT fk_customers_seller FOREIGN KEY (s_id) REFERENCES sellers(s_id)"))
                        db.session.commit()
                        print(f"Migration completed: s_id column added to {customer_table} table successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("s_id column already exists, skipping migration.")
                        else:
                            print(f"Error adding s_id column: {e}")
                            db.session.rollback()
                else:
                    print(f"s_id column already exists in {customer_table} table, no migration needed.")
                
                if 'is_synced' not in customer_columns:
                    print(f"Adding is_synced column to {customer_table} table...")
                    try:
                        db.session.execute(text(f"ALTER TABLE {customer_table} ADD COLUMN is_synced BOOLEAN NOT NULL DEFAULT TRUE"))
                        db.session.commit()
                        print(f"Migration completed: is_synced column added to {customer_table} table successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("is_synced column already exists, skipping migration.")
                        else:
                            print(f"Error adding is_synced column: {e}")
                            db.session.rollback()
                else:
                    print(f"is_synced column already exists in {customer_table} table, no migration needed.")
            
            # Check if product/products table exists and add is_synced column if needed
            product_table = 'product' if 'product' in tables else ('products' if 'products' in tables else None)
            if product_table:
                product_columns = [col['name'] for col in inspector.get_columns(product_table)]
                if 'is_synced' not in product_columns:
                    print(f"Adding is_synced column to {product_table} table...")
                    try:
                        db.session.execute(text(f"ALTER TABLE {product_table} ADD COLUMN is_synced BOOLEAN NOT NULL DEFAULT TRUE"))
                        db.session.commit()
                        print(f"Migration completed: is_synced column added to {product_table} table successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("is_synced column already exists, skipping migration.")
                        else:
                            print(f"Error adding is_synced column: {e}")
                            db.session.rollback()
                else:
                    print(f"is_synced column already exists in {product_table} table, no migration needed.")
                
                # Check if p_brand column exists in product table
                if 'p_brand' not in product_columns:
                    print(f"Adding p_brand column to {product_table} table...")
                    try:
                        db.session.execute(text(f"ALTER TABLE {product_table} ADD COLUMN p_brand VARCHAR(100) NULL"))
                        db.session.commit()
                        print(f"Migration completed: p_brand column added to {product_table} table successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("p_brand column already exists, skipping migration.")
                        else:
                            print(f"Error adding p_brand column: {e}")
                            db.session.rollback()
                else:
                    print(f"p_brand column already exists in {product_table} table, no migration needed.")
            
            # Check if sellers table exists and add s_logo column if needed
            if 'sellers' in tables:
                seller_columns = [col['name'] for col in inspector.get_columns('sellers')]
                if 's_logo' not in seller_columns:
                    print("Adding s_logo column to sellers table...")
                    try:
                        db.session.execute(text("ALTER TABLE sellers ADD COLUMN s_logo VARCHAR(255) NULL"))
                        db.session.commit()
                        print("Migration completed: s_logo column added to sellers table successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("s_logo column already exists, skipping migration.")
                        else:
                            print(f"Error adding s_logo column: {e}")
                            db.session.rollback()
                else:
                    print("s_logo column already exists in sellers table, no migration needed.")
                
                if 's_theme' not in seller_columns:
                    print("Adding s_theme column to sellers table...")
                    try:
                        db.session.execute(text("ALTER TABLE sellers ADD COLUMN s_theme VARCHAR(20) DEFAULT 'system' NULL"))
                        db.session.commit()
                        print("Migration completed: s_theme column added to sellers table successfully!")
                    except (OperationalError, ProgrammingError) as e:
                        error_msg = str(e).lower()
                        if 'duplicate column name' in error_msg or 'already exists' in error_msg:
                            print("s_theme column already exists, skipping migration.")
                        else:
                            print(f"Error adding s_theme column: {e}")
                            db.session.rollback()
                else:
                    print("s_theme column already exists in sellers table, no migration needed.")
    except Exception as e:
        print(f"Migration check error: {e}")
        try:
            db.session.rollback()
        except:
            pass

def generate_next_product_id():
    """Generate next product ID using dictionary-based approach"""
    existing_ids = {pid for (pid,) in db.session.query(Product.p_id).all()}
    max_num = 0
    
    # Extract numbers from existing P### format IDs
    for pid in existing_ids:
        if pid.startswith('P') and len(pid) == 4:
            try:
                num = int(pid[1:])
                if num > max_num:
                    max_num = num
            except ValueError:
                continue
    
    # Find next available ID
    while True:
        max_num += 1
        candidate = f"P{max_num:03d}"
        if candidate not in existing_ids:
            return candidate

def generate_next_customer_id():
    """Generate next customer ID safely to avoid duplicates"""
    existing_ids = {cid for (cid,) in db.session.query(Customer.c_id).all()}
    max_num = 0
    
    # Extract numbers from existing C### format IDs
    for cid in existing_ids:
        if cid and cid.startswith('C') and len(cid) == 4:
            try:
                num = int(cid[1:])
                if num > max_num:
                    max_num = num
            except ValueError:
                continue
    
    # Find next available ID
    while True:
        max_num += 1
        candidate = f"C{max_num:03d}"
        if candidate not in existing_ids:
            return candidate

def get_gemini_api_keys():
    """Retrieve all configured Gemini API keys from the environment for rotation pool"""
    from dotenv import load_dotenv
    load_dotenv(override=True)
    keys_str = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
    keys = [k.strip() for k in keys_str.split(",") if k.strip()]
    for i in range(2, 6):
        k = os.environ.get(f"GEMINI_API_KEY_{i}")
        if k and k.strip() and k.strip() not in keys:
            keys.append(k.strip())
    return keys

def convert_file_with_cloudconvert(file_bytes, filename, target_format="pdf"):
    import requests
    import time
    
    api_key = os.environ.get("CLOUDCONVERT_API_KEY")
    if not api_key:
        raise Exception("CLOUDCONVERT_API_KEY is not configured in the environment.")
        
    # Step 1: Create a Job
    url = "https://api.cloudconvert.com/v2/jobs"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    
    payload = {
        "tasks": {
            "import-1": {
                "operation": "import/upload"
            },
            "convert-1": {
                "operation": "convert",
                "input": "import-1",
                "output_format": target_format
            },
            "export-1": {
                "operation": "export/url",
                "input": "convert-1"
            }
        }
    }
    
    print(f"Creating CloudConvert job to convert {filename} to {target_format}...")
    response = requests.post(url, json=payload, headers=headers, timeout=20)
    response.raise_for_status()
    job_data = response.json()["data"]
    
    # Find import-1 task
    import_task = next(t for t in job_data["tasks"] if t["name"] == "import-1")
    upload_url = import_task["result"]["form"]["url"]
    upload_fields = import_task["result"]["form"]["fields"]
    
    # Step 2: Upload the file
    files = {
        'file': (filename, file_bytes)
    }
    print(f"Uploading file {filename} to CloudConvert storage...")
    upload_response = requests.post(upload_url, data=upload_fields, files=files, timeout=30)
    upload_response.raise_for_status()
    
    # Step 3: Wait for job completion (poll up to 30 seconds)
    job_id = job_data["id"]
    status_url = f"https://api.cloudconvert.com/v2/jobs/{job_id}"
    
    print("Waiting for CloudConvert job completion...")
    for _ in range(30):
        time.sleep(1)
        status_response = requests.get(status_url, headers=headers, timeout=10)
        status_response.raise_for_status()
        job_status = status_response.json()["data"]
        
        # Check overall status
        status = job_status["status"]
        if status == "finished":
            # Find export-1 task
            export_task = next(t for t in job_status["tasks"] if t["name"] == "export-1")
            file_info = export_task["result"]["files"][0]
            download_url = file_info["url"]
            new_filename = file_info["filename"]
            
            # Step 4: Download converted file
            print(f"Downloading converted file {new_filename} from CloudConvert...")
            download_response = requests.get(download_url, timeout=30)
            download_response.raise_for_status()
            return download_response.content, new_filename
        elif status == "failed":
            # Extract failure message if any
            fail_msg = "CloudConvert job failed."
            for t in job_status["tasks"]:
                if t.get("message"):
                    fail_msg += f" Task {t.get('name')}: {t.get('message')}"
            raise Exception(fail_msg)
            
    raise Exception("CloudConvert conversion timed out.")

def extract_text_from_pdf(file_bytes):
    import io
    import pypdf
    text = ""
    try:
        reader = pypdf.PdfReader(io.BytesIO(file_bytes))
        for page in reader.pages:
            page_text = page.extract_text()
            if page_text:
                text += page_text + "\n"
    except Exception as e:
        print(f"Error extracting text from PDF: {e}")
    return text

def digitalize_bill_with_groq(file_bytes, mime_type):
    import requests
    import json
    
    groq_api_key = os.environ.get("GROQ_API_KEY")
    if not groq_api_key:
        raise Exception("GROQ_API_KEY is not configured in the environment.")
        
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {groq_api_key}",
        "Content-Type": "application/json"
    }
    
    system_prompt = (
        "You are an expert OCR parser. Extract all details from this receipt or bill into a clean JSON structure.\n"
        "Output must be a valid JSON object matching this schema:\n"
        "{\n"
        "  \"vendor_name\": \"Name of the vendor or merchant or shop (string)\",\n"
        "  \"buyer_name\": \"Name of the buyer or customer/recipient if explicitly written on the bill, else null (string or null)\",\n"
        "  \"invoice_no\": \"Invoice or bill number if present, else null (string or null)\",\n"
        "  \"billing_date\": \"Billing date in YYYY-MM-DD format if present, else null (string or null)\",\n"
        "  \"due_date\": \"Due date in YYYY-MM-DD format if present, else null (string or null)\",\n"
        "  \"subtotal\": subtotal amount before tax (float),\n"
        "  \"tax\": tax amount (float),\n"
        "  \"total_amount\": total amount including tax (float),\n"
        "  \"items\": [\n"
        "    {\n"
        "      \"product_name\": \"Name of the item/product (string)\",\n"
        "      \"quantity\": quantity (integer),\n"
        "      \"price\": unit price (float),\n"
        "      \"discount\": discount amount for this item (float)\n"
        "    }\n"
        "  ],\n"
        "  \"is_paid\": true if paid or zero balance due, else false (boolean)\n"
        "}"
    )
    
    if 'pdf' in mime_type.lower():
        pdf_text = extract_text_from_pdf(file_bytes)
        if not pdf_text.strip():
            raise Exception("Failed to extract any text from the uploaded PDF for Groq.")
            
        payload = {
            "model": "llama-3.3-70b-versatile",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Extract invoice details from this text:\n\n{pdf_text}"}
            ],
            "temperature": 0.1,
            "response_format": {"type": "json_object"}
        }
    else:
        raise Exception("Image digitization is not supported on Groq fallback as no vision models are available on your Groq key. Please verify your Gemini API keys.")

    try:
        response = requests.post(url, json=payload, headers=headers, timeout=30)
        response.raise_for_status()
        data = response.json()
        return data["choices"][0]["message"]["content"]
    except Exception as e:
        print(f"Groq digitization failed: {e}")
        raise e

def login_required(f):
    from functools import wraps
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def role_required(role):
    def decorator(f):
        from functools import wraps
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if 'user_role' not in session or session['user_role'] != role:
                flash('Access denied. Insufficient permissions.', 'error')
                user_role = session.get('user_role')
                if user_role == 'admin':
                    return redirect(url_for('admin_dashboard'))
                elif user_role == 'seller':
                    return redirect(url_for('seller_dashboard'))
                elif user_role == 'customer':
                    return redirect(url_for('customer_dashboard'))
                return redirect(url_for('login'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator

def log_activity(action_type, description):
    """Log an activity for the current user"""
    if 'user_id' in session and 'user_role' in session:
        activity = Activity(
            user_id=session['user_id'],
            user_role=session['user_role'],
            action_type=action_type,
            description=description
        )
        db.session.add(activity)
        db.session.commit()

def update_overdue_invoices():
    """Update invoice status to overdue if current date > due_date"""
    today = date.today()
    overdue_invoices = Invoice.query.filter(
        Invoice.status.in_(['pending', 'overdue']),
        Invoice.due_date.isnot(None),
        Invoice.due_date < today
    ).all()
    
    for invoice in overdue_invoices:
        if invoice.status != 'overdue':
            invoice.status = 'overdue'
    
    if overdue_invoices:
        db.session.commit()

def restore_stock_on_cancellation(invoice):
    """Restore product stock when invoice is cancelled"""
    for item in invoice.items:
        product = item.product
        if product:
            product.p_stock = product.p_stock + item.item_quantity

_git_commit_cache = None

def get_git_commit_info():
    global _git_commit_cache
    if _git_commit_cache is not None:
        return _git_commit_cache
        
    import subprocess
    try:
        commit_hash = subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD'], text=True).strip()
        commit_message = subprocess.check_output(['git', 'log', '-1', '--format=%s', 'HEAD'], text=True).strip()
        commit_date = subprocess.check_output(['git', 'log', '-1', '--format=%cd', '--date=format:%Y-%m-%d %H:%M:%S', 'HEAD'], text=True).strip()
        _git_commit_cache = {
            'hash': commit_hash,
            'message': commit_message,
            'date': commit_date,
            'url': f"https://github.com/Kush11318/Invoice-Management-System-with-AI-Assistant/commit/{commit_hash}"
        }
    except Exception as e:
        print(f"Error getting git commit info: {e}")
        _git_commit_cache = {
            'hash': 'Unknown',
            'message': 'No commit info available',
            'date': 'N/A',
            'url': '#'
        }
    return _git_commit_cache

@app.context_processor
def inject_git_commit():
    return {'git_commit': get_git_commit_info()}

@app.template_filter('indian_format')
def indian_format(value):
    try:
        # Format a number to Indian currency system (e.g. 159676.42 -> 1,59,676.42)
        val_str = f"{float(value):.2f}"
        parts = val_str.split('.')
        integer_part = parts[0]
        decimal_part = parts[1]
        
        if len(integer_part) <= 3:
            return f"{integer_part}.{decimal_part}"
            
        last_three = integer_part[-3:]
        remaining = integer_part[:-3]
        
        pairs = []
        while remaining:
            if len(remaining) >= 2:
                pairs.insert(0, remaining[-2:])
                remaining = remaining[:-2]
            else:
                pairs.insert(0, remaining)
                remaining = ''
        
        return ",".join(pairs) + "," + last_three + "." + decimal_part
    except Exception:
        return value

@app.route('/')
def index():
    if 'user_id' in session:
        user_role = session.get('user_role')
        if user_role == 'admin':
            return redirect(url_for('admin_dashboard'))
        elif user_role == 'customer':
            return redirect(url_for('customer_dashboard'))
        return redirect(url_for('seller_dashboard'))
    return redirect(url_for('login'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'user_id' in session:
        user_role = session.get('user_role')
        if user_role == 'admin':
            return redirect(url_for('admin_dashboard'))
        elif user_role == 'customer':
            return redirect(url_for('customer_dashboard'))
        elif user_role == 'seller':
            return redirect(url_for('seller_dashboard'))

    if request.method == 'POST':
        email = request.form['email']
        password = request.form['password']
        
        # Check if user is admin
        if email == 'admin@admin.com' and password == 'admin':
            session['user_id'] = 'ADMIN'
            session['user_name'] = 'Admin'
            session['user_email'] = 'admin@admin.com'
            session['user_role'] = 'admin'
            return redirect(url_for('admin_dashboard'))
        
        # Check if user is a seller
        seller = Seller.query.filter_by(s_email=email).first()
        if seller and seller.check_password(password):
            session['user_id'] = seller.s_id
            session['user_name'] = seller.s_name
            session['user_email'] = seller.s_email
            session['user_role'] = 'seller'
            session['user_theme'] = seller.s_theme or 'system'
            return redirect(url_for('seller_dashboard'))
        
        # Check if user is a customer
        customer = Customer.query.filter_by(c_email=email).first()
        if customer and customer.check_password(password):
            session['user_id'] = customer.c_id
            session['user_name'] = customer.c_name
            session['user_email'] = customer.c_email
            session['user_role'] = 'customer'
            return redirect(url_for('customer_dashboard'))
        
        flash('Invalid email or password', 'error')
    
    return render_template('auth/login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if 'user_id' in session:
        user_role = session.get('user_role')
        if user_role == 'admin':
            return redirect(url_for('admin_dashboard'))
        elif user_role == 'customer':
            return redirect(url_for('customer_dashboard'))
        elif user_role == 'seller':
            return redirect(url_for('seller_dashboard'))

    if request.method == 'POST':
        name = request.form['name']
        email = request.form['email']
        phone = request.form['phone']
        address = request.form['address']
        password = request.form['password']
        role = request.form['role']
        
        try:
            if role == 'seller':
                # Check if seller email already exists
                existing_seller = Seller.query.filter_by(s_email=email).first()
                if existing_seller:
                    flash('Seller email already exists', 'error')
                    return render_template('auth/register.html')
                
                # Generate unique seller ID
                seller_count = Seller.query.count()
                seller_id = f"S{seller_count + 1:03d}"
                
                # Create new seller
                seller = Seller(
                    s_id=seller_id,
                    s_name=name,
                    s_email=email,
                    s_address=address,
                    s_phone=phone
                )
                seller.set_password(password)
                db.session.add(seller)
                db.session.commit()
                
                # Auto-login
                session['user_id'] = seller.s_id
                session['user_name'] = seller.s_name
                session['user_email'] = seller.s_email
                session['user_role'] = 'seller'
                
            
            flash('Registration successful!', 'success')
            return redirect(url_for('seller_dashboard'))
                
        except Exception:
            db.session.rollback()
            flash('Registration failed. Please try again.', 'error')
    
    return render_template('auth/register.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out', 'info')
    return redirect(url_for('login'))

@app.route('/customer')
@login_required
@role_required('customer')
def customer_dashboard():
    # Fetch customer invoices
    invoices = Invoice.query.filter_by(c_id=session['user_id']).order_by(Invoice.invoice_datetime.desc()).all()
    
    # Calculate customer statistics
    total_invoices = len(invoices)
    total_amount = sum(float(inv.amount) for inv in invoices)
    pending_invoices = sum(1 for inv in invoices if inv.status in ['pending', 'overdue'])
    paid_invoices = sum(1 for inv in invoices if inv.status == 'paid')
    
    stats = {
        'total_invoices': total_invoices,
        'total_amount': total_amount,
        'pending_invoices': pending_invoices,
        'paid_invoices': paid_invoices
    }
    
    return render_template('customer/dashboard.html', stats=stats, invoices=invoices)

def refresh_demo_data_dates():
    """Dynamically shift the mock data invoice dates so they are always fresh,
    allowing the demo dashboard to show logical growth and overdue days."""
    from datetime import date
    # Check if already refreshed in this session today to prevent redundant writes
    today_str = date.today().isoformat()
    if session.get('demo_dates_refreshed') == today_str:
        return
        
    try:
        from datetime import datetime, timedelta
        from extensions import db
        from models import Invoice
        
        # Define offsets for the seeded invoices to show stable, beautiful dashboard figures.
        offsets = {
            # Paid Invoices:
            "INV-2024-001": (90, "paid"),
            "INV-2024-002": (85, "paid"),
            "INV-2024-003": (80, "paid"),
            "INV-2024-004": (75, "paid"),
            "INV-2024-005": (70, "paid"),
            "INV-2024-006": (65, "paid"),
            "INV-2024-007": (10, "paid"),      # 10 days ago (this month)
            "INV-2024-008": (55, "paid"),
            "INV-2024-009": (45, "paid"),
            "INV-2024-010": (25, "paid"),      # 25 days ago (this month)
            "INV-2024-011": (15, "paid"),      # 15 days ago (this month)
            "INV-2024-012": (5, "paid"),       # 5 days ago (this month)
            
            # Pending Invoices:
            "INV-2025-001": (20, "pending"),
            "INV-2025-002": (15, "pending"),
            "INV-2025-003": (10, "pending"),
            "INV-2025-004": (5, "pending"),
            "INV-2025-005": (3, "pending"),
            
            # Overdue Invoices:
            "INV-OD-001": (50, "overdue"),
            "INV-OD-002": (45, "overdue"),
            "INV-OD-003": (38, "overdue"),
        }
        
        today = date.today()
        now = datetime.now()
        
        invoices = Invoice.query.filter_by(s_id="DEMO01").all()
        for inv in invoices:
            if inv.invoice_no in offsets:
                days_ago, default_status = offsets[inv.invoice_no]
                
                # Preserve any user status updates in the demo account
                current_status = inv.status.lower() if inv.status else default_status
                inv.invoice_datetime = now - timedelta(days=days_ago)
                
                if current_status == 'overdue':
                    inv.due_date = today - timedelta(days=days_ago - 30) if days_ago > 30 else today - timedelta(days=5)
                elif current_status == 'pending':
                    inv.due_date = today + timedelta(days=30 - days_ago) if days_ago < 30 else today + timedelta(days=5)
                else:
                    inv.due_date = today - timedelta(days=inv_date_diff if (inv_date_diff := days_ago - 15) > 0 else 5)
                    
        db.session.commit()
        session['demo_dates_refreshed'] = today_str
    except Exception as e:
        db.session.rollback()
        print(f"Error refreshing demo dates: {e}")

@app.route('/seller')
@login_required
@role_required('seller')
def seller_dashboard():
    # Dynamically refresh demo invoices' dates to prevent stale data metrics over time
    if session.get('user_id') == 'DEMO01':
        refresh_demo_data_dates()
        
    # Calculate stats from database
    total_products = Product.query.filter_by(s_id=session['user_id'], is_synced=True).count()
    # Count customers created by this seller
    total_customers = Customer.query.filter_by(s_id=session['user_id'], is_synced=True).count()
    total_invoices = Invoice.query.filter_by(s_id=session['user_id'], is_bill=False).count()
    
    # Aggregate counts and sums directly from the database in 3 queries
    paid_stats = db.session.query(
        db.func.count(Invoice.invoice_no),
        db.func.sum(Invoice.amount)
    ).filter(
        Invoice.s_id == session['user_id'],
        Invoice.status == 'paid',
        Invoice.is_bill == False
    ).first()
    paid_invoices_count = paid_stats[0] or 0
    revenue_collected = float(paid_stats[1] or 0.0)

    pending_stats = db.session.query(
        db.func.count(Invoice.invoice_no),
        db.func.sum(Invoice.amount)
    ).filter(
        Invoice.s_id == session['user_id'],
        Invoice.status == 'pending',
        Invoice.is_bill == False
    ).first()
    unpaid_invoices_count = pending_stats[0] or 0
    pending_revenue = float(pending_stats[1] or 0.0)

    overdue_stats = db.session.query(
        db.func.count(Invoice.invoice_no),
        db.func.sum(Invoice.amount)
    ).filter(
        Invoice.s_id == session['user_id'],
        Invoice.status == 'overdue',
        Invoice.is_bill == False
    ).first()
    overdue_invoices_count = overdue_stats[0] or 0
    overdue_revenue = float(overdue_stats[1] or 0.0)

    revenue_due = pending_revenue + overdue_revenue
    
    # Calculate real dynamic revenue growth (last 30 days vs 30 to 60 days ago)
    now = datetime.now()
    thirty_days_ago = now - timedelta(days=30)
    sixty_days_ago = now - timedelta(days=60)
    
    this_month_paid_val = db.session.query(db.func.sum(Invoice.amount)).filter(
        Invoice.s_id == session['user_id'],
        Invoice.status == 'paid',
        Invoice.is_bill == False,
        Invoice.invoice_datetime >= thirty_days_ago
    ).scalar() or 0.0
    
    last_month_paid_val = db.session.query(db.func.sum(Invoice.amount)).filter(
        Invoice.s_id == session['user_id'],
        Invoice.status == 'paid',
        Invoice.is_bill == False,
        Invoice.invoice_datetime >= sixty_days_ago,
        Invoice.invoice_datetime < thirty_days_ago
    ).scalar() or 0.0
    
    this_month_paid_revenue = float(this_month_paid_val)
    last_month_paid_revenue = float(last_month_paid_val)
    
    if last_month_paid_revenue > 0:
        revenue_growth_pct = ((this_month_paid_revenue - last_month_paid_revenue) / last_month_paid_revenue) * 100
    else:
        revenue_growth_pct = 100.0 if this_month_paid_revenue > 0 else 0.0
        
    # Calculate real average due days for pending/overdue invoices
    today = date.today()
    due_dates = db.session.query(Invoice.due_date).filter(
        Invoice.s_id == session['user_id'],
        Invoice.status.in_(['pending', 'overdue']),
        Invoice.is_bill == False,
        Invoice.due_date.isnot(None)
    ).all()
    
    if due_dates:
        days_diffs = [(d[0] - today).days for d in due_dates if d[0]]
        if days_diffs:
            avg_days = sum(days_diffs) / len(days_diffs)
            if avg_days >= 0:
                revenue_due_note = f"Average due in {int(round(avg_days))} days"
            else:
                revenue_due_note = f"Average overdue by {int(round(abs(avg_days)))} days"
        else:
            revenue_due_note = "No due dates set"
    else:
        revenue_due_note = "No pending invoices"
    
    # Get recent activities for this seller
    recent_activities = Activity.query.filter_by(user_id=session['user_id']).order_by(Activity.timestamp.desc()).limit(5).all()
    
    stats = {
        'total_products': total_products,
        'total_customers': total_customers,
        'total_invoices': total_invoices,
        'paid_invoices': paid_invoices_count,
        'unpaid_invoices': unpaid_invoices_count,
        'overdue_invoices': overdue_invoices_count,
        'revenue_collected': revenue_collected,
        'revenue_due': revenue_due,
        'revenue_growth_pct': revenue_growth_pct,
        'revenue_due_note': revenue_due_note
    }
    
    return render_template('seller/dashboard.html', stats=stats, activities=recent_activities)

@app.route('/seller/activities')
@app.route('/seller/activity')
@login_required
@role_required('seller')
def seller_activities():
    filter_type = request.args.get('filter', 'all').lower()
    search_query = request.args.get('q', '').strip()
    
    query = Activity.query.filter_by(user_id=session['user_id'])
    
    if filter_type == 'invoices':
        query = query.filter(Activity.action_type.in_([
            'invoice_created', 'invoice_paid', 'invoice_deleted', 'invoice_updated', 'invoice_notes_updated'
        ]))
    elif filter_type == 'products':
        query = query.filter(Activity.action_type.in_([
            'product_added', 'product_updated', 'product_deleted'
        ]))
    elif filter_type == 'customers':
        query = query.filter(Activity.action_type.in_([
            'customer_created', 'customer_updated', 'customer_deleted'
        ]))
    elif filter_type == 'ai':
        query = query.filter(Activity.action_type.in_(['bill_digitized']))
    elif filter_type == 'system':
        query = query.filter(Activity.action_type.in_(['profile_update']))
        
    if search_query:
        query = query.filter(Activity.description.ilike(f'%{search_query}%'))
        
    activities = query.order_by(Activity.timestamp.desc()).all()
    
    return render_template(
        'seller/activities.html',
        activities=activities,
        filter_type=filter_type,
        search_query=search_query,
        total_count=len(activities)
    )

@app.route('/seller/settings', methods=['GET', 'POST'])
@login_required
@role_required('seller')
def seller_settings():
    seller = db.session.get(Seller, session['user_id'])
    if not seller:
        flash('Seller not found.', 'error')
        return redirect(url_for('login'))
        
    if request.method == 'POST':
        # Handlers for text fields
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()
        phone = request.form.get('phone', '').strip()
        address = request.form.get('address', '').strip()
        theme = request.form.get('theme', 'system').strip().lower()
        remove_logo = request.form.get('remove_logo') == 'true'
        
        if theme not in {'light', 'dark', 'system'}:
            theme = 'system'
        
        # Validation
        if not name or not email:
            flash('Name and Email are required.', 'error')
            return render_template('seller/settings.html', seller=seller)
            
        # Check if email is already in use by another seller
        existing_seller = Seller.query.filter(Seller.s_email == email, Seller.s_id != seller.s_id).first()
        if existing_seller:
            flash('Email is already in use by another seller.', 'error')
            return render_template('seller/settings.html', seller=seller)
            
        # Handle Logo File Upload
        logo_file = request.files.get('logo')
        
        # Create uploads folder if not exists
        upload_folder = os.path.join(app.static_folder, 'uploads', 'logos')
        if not os.path.exists(upload_folder):
            os.makedirs(upload_folder)
            
        # Remove logo if requested
        if remove_logo:
            if seller.s_logo:
                old_logo_path = os.path.join(app.static_folder, seller.s_logo)
                if os.path.exists(old_logo_path):
                    try:
                        os.remove(old_logo_path)
                    except Exception as e:
                        print(f"Error removing old logo: {e}")
                seller.s_logo = None
                
        elif logo_file and logo_file.filename != '':
            # Validate extension
            ext = logo_file.filename.rsplit('.', 1)[1].lower() if '.' in logo_file.filename else ''
            if ext not in {'png', 'jpg', 'jpeg', 'gif', 'webp', 'svg'}:
                flash('Invalid image format. Allowed formats: PNG, JPG, JPEG, GIF, WEBP, SVG.', 'error')
                return render_template('seller/settings.html', seller=seller)
                
            # Read file length to check size (limit 2MB)
            logo_file.seek(0, os.SEEK_END)
            file_length = logo_file.tell()
            logo_file.seek(0) # reset pointer
            if file_length > 2 * 1024 * 1024:
                flash('File size exceeds 2MB limit.', 'error')
                return render_template('seller/settings.html', seller=seller)
                
            # Remove old logo if it exists
            if seller.s_logo:
                old_logo_path = os.path.join(app.static_folder, seller.s_logo)
                if os.path.exists(old_logo_path):
                    try:
                        os.remove(old_logo_path)
                    except Exception as e:
                        print(f"Error removing old logo: {e}")
            
            # Secure new filename
            import time
            from werkzeug.utils import secure_filename
            safe_filename = f"logo_{seller.s_id}_{int(time.time())}.{ext}"
            logo_file.save(os.path.join(upload_folder, safe_filename))
            
            # Save relative path (relative to static/)
            seller.s_logo = f"uploads/logos/{safe_filename}"
            
        # Update database fields
        seller.s_name = name
        seller.s_email = email
        seller.s_phone = phone
        seller.s_address = address
        seller.s_theme = theme
        
        db.session.commit()
        
        # Sync session variables
        session['user_name'] = name
        session['user_email'] = email
        session['user_theme'] = theme
        
        log_activity('profile_update', 'Updated organization settings and profile details.')
        flash('Settings updated successfully!', 'success')
        return redirect(url_for('seller_settings'))
        
    return render_template('seller/settings.html', seller=seller)

@app.route('/seller/academy')
@login_required
@role_required('seller')
def seller_academy():
    return render_template('seller/academy.html')

@app.route('/seller/products')
@login_required
@role_required('seller')
def seller_products():
    q = request.args.get('q', '').strip()
    name_q = request.args.get('name', '').strip()
    brand_q = request.args.get('brand', '').strip()
    stock_status = request.args.get('stock_status', '').strip()
    min_price_str = request.args.get('min_price', '').strip()
    max_price_str = request.args.get('max_price', '').strip()

    base_query = Product.query.filter_by(s_id=session['user_id'], is_synced=True)

    # Universal search
    if q:
        q_lower = q.lower()
        search_clauses = [
            Product.p_name.ilike(f"%{q}%"),
            Product.p_id.ilike(f"%{q}%"),
            Product.p_brand.ilike(f"%{q}%")
        ]
        
        # Stock status matching in universal search
        if any(w in q_lower for w in ['out of stock', 'out-of-stock', 'zero stock']):
            search_clauses.append(Product.p_stock == 0)
        elif any(w in q_lower for w in ['low stock', 'low-stock']):
            search_clauses.append(and_(Product.p_stock > 0, Product.p_stock < 10))
        elif any(w in q_lower for w in ['in stock', 'in-stock', 'available']):
            search_clauses.append(Product.p_stock >= 10)

        # Price matching (numeric check)
        clean_num = re.sub(r'[^\d.]', '', q)
        if clean_num:
            try:
                num_val = float(clean_num)
                search_clauses.append(and_(Product.p_price >= Decimal(str(num_val * 0.9)), Product.p_price <= Decimal(str(num_val * 1.1))))
            except (ValueError, ArithmeticError):
                pass

        base_query = base_query.filter(or_(*search_clauses))

    # Specific filter by Name
    if name_q:
        base_query = base_query.filter(Product.p_name.ilike(f"%{name_q}%"))

    # Specific filter by Brand / Company
    if brand_q:
        base_query = base_query.filter(Product.p_brand.ilike(f"%{brand_q}%"))

    # Specific filter by Stock Status
    if stock_status == 'in_stock':
        base_query = base_query.filter(Product.p_stock >= 10)
    elif stock_status == 'low_stock':
        base_query = base_query.filter(and_(Product.p_stock > 0, Product.p_stock < 10))
    elif stock_status == 'out_of_stock':
        base_query = base_query.filter(Product.p_stock == 0)

    # Specific filter by Price range
    if min_price_str:
        try:
            min_val = Decimal(min_price_str)
            base_query = base_query.filter(Product.p_price >= min_val)
        except (ValueError, ArithmeticError):
            pass
    if max_price_str:
        try:
            max_val = Decimal(max_price_str)
            base_query = base_query.filter(Product.p_price <= max_val)
        except (ValueError, ArithmeticError):
            pass

    products = base_query.all()

    # Get available distinct brands for filter autocomplete/dropdown
    available_brands = [
        b[0] for b in db.session.query(Product.p_brand)
        .filter_by(s_id=session['user_id'], is_synced=True)
        .filter(Product.p_brand.isnot(None), Product.p_brand != '')
        .distinct().all() if b[0]
    ]
    available_brands.sort()

    return render_template(
        'seller/products.html',
        products=products,
        q=q,
        name_q=name_q,
        brand_q=brand_q,
        stock_status=stock_status,
        min_price=min_price_str,
        max_price=max_price_str,
        available_brands=available_brands
    )

@app.route('/seller/products/add', methods=['GET', 'POST'])
@login_required
@role_required('seller')
def add_product():
    if request.method == 'POST':
        try:
            name = request.form['name']
            brand = request.form.get('brand', '').strip()
            price = Decimal(request.form['price'])
            description = request.form['description']
            stock = int(request.form['stock'])
            
            # Generate product ID safely (avoid duplicates)
            product_id = generate_next_product_id()
            
            new_product = Product(
                p_id=product_id,
                p_name=name,
                p_brand=brand,
                p_price=price,
                p_description=description,
                p_stock=stock,
                s_id=session['user_id']
            )
            
            db.session.add(new_product)
            db.session.commit()
            
            # Log activity
            log_activity('product_added', f'Added new product "{name}"')
            
            flash('Product added successfully!', 'success')
            return redirect(url_for('seller_products'))
            
        except Exception:
            db.session.rollback()
            flash('Failed to add product', 'error')
    
    return render_template('seller/add_product.html')

@app.route('/seller/products/edit/<product_id>', methods=['GET', 'POST'])
@login_required
@role_required('seller')
def edit_product(product_id):
    product = Product.query.filter_by(p_id=product_id, s_id=session['user_id']).first()
    
    if not product:
        flash('Product not found', 'error')
        return redirect(url_for('seller_products'))

    if request.method == 'GET':
        return redirect(url_for('seller_product_detail', product_id=product.p_id, edit='true'))

    batches = ProductBatch.query.filter_by(p_id=product_id, s_id=session['user_id']).order_by(ProductBatch.receipt_date.desc()).all()
    if not batches:
        batches = seed_initial_product_batches(product)
    
    if request.method == 'POST':
        try:
            import uuid
            product.p_name = request.form['name']
            product.p_brand = request.form.get('brand', '').strip()
            product.p_price = Decimal(request.form['price'])
            product.p_description = request.form['description']

            # Handle existing batches modification
            batch_ids = request.form.getlist('batch_id[]')
            batch_numbers = request.form.getlist('batch_number[]')
            distributor_names = request.form.getlist('distributor_name[]')
            receipt_dates = request.form.getlist('receipt_date[]')
            initial_qtys = request.form.getlist('initial_qty[]')
            remaining_qtys = request.form.getlist('remaining_qty[]')
            delete_batch_ids = request.form.getlist('delete_batch_id[]')

            # Delete any batches marked for removal
            for del_id in delete_batch_ids:
                if del_id:
                    del_b = ProductBatch.query.filter_by(batch_id=del_id, s_id=session['user_id']).first()
                    if del_b:
                        db.session.delete(del_b)
            db.session.flush()

            # Update existing or add submitted batches
            total_batch_stock = 0
            for i in range(len(batch_ids)):
                b_id = batch_ids[i].strip()
                b_num = batch_numbers[i].strip() if i < len(batch_numbers) else ''
                b_dist = distributor_names[i].strip() if i < len(distributor_names) else ''
                b_date_str = receipt_dates[i].strip() if i < len(receipt_dates) else ''
                b_init = int(initial_qtys[i]) if i < len(initial_qtys) and initial_qtys[i].isdigit() else 0
                b_rem = int(remaining_qtys[i]) if i < len(remaining_qtys) and remaining_qtys[i].isdigit() else 0
                b_rem = min(b_init, max(0, b_rem))

                b_date = date.today()
                if b_date_str:
                    try:
                        b_date = datetime.strptime(b_date_str, '%Y-%m-%d').date()
                    except Exception:
                        b_date = date.today()

                if b_id and not b_id.startswith('NEW_'):
                    existing_b = ProductBatch.query.filter_by(batch_id=b_id, s_id=session['user_id']).first()
                    if existing_b:
                        if b_num: existing_b.batch_number = b_num
                        if b_dist: existing_b.distributor_name = b_dist
                        existing_b.receipt_date = b_date
                        existing_b.initial_qty = b_init
                        existing_b.remaining_qty = b_rem
                        total_batch_stock += b_rem
                elif b_num:
                    new_b_id = f"BTH_{product.p_id}_{uuid.uuid4().hex[:8]}"
                    new_b = ProductBatch(
                        batch_id=new_b_id,
                        batch_number=b_num,
                        p_id=product.p_id,
                        receipt_date=b_date,
                        initial_qty=b_init,
                        remaining_qty=b_rem,
                        distributor_name=b_dist or 'Primary Vendor',
                        s_id=session['user_id']
                    )
                    db.session.add(new_b)
                    total_batch_stock += b_rem

            db.session.flush()
            # If batch rows were submitted, sync product stock from batches, else use form stock
            if batch_ids:
                all_b = ProductBatch.query.filter_by(p_id=product.p_id, s_id=session['user_id']).all()
                product.p_stock = sum(b.remaining_qty for b in all_b)
            else:
                product.p_stock = int(request.form.get('stock', product.p_stock or 0))
            
            db.session.commit()
            log_activity('product_updated', f'Updated product "{product.p_name}" and its batch details')
            flash('Product and batch details updated successfully!', 'success')
            return redirect(url_for('seller_product_detail', product_id=product.p_id))
            
        except Exception as e:
            db.session.rollback()
            flash(f'Failed to update product: {str(e)}', 'error')
    
    return render_template('seller/edit_product.html', product=product, batches=batches)

@app.route('/seller/products/<product_id>', methods=['GET', 'POST'])
@login_required
@role_required('seller')
def seller_product_detail(product_id):
    product = Product.query.filter_by(p_id=product_id, s_id=session['user_id']).first_or_404()

    if request.method == 'POST':
        try:
            import uuid
            name = request.form.get('name', '').strip()
            brand = request.form.get('brand', '').strip()
            price_val = request.form.get('price', '0').strip()
            description = request.form.get('description', '').strip()
            save_mode = request.form.get('save_mode', 'update').strip() # 'update' or 'copy'

            price = Decimal(price_val)

            # Extract batch arrays if submitted with form
            batch_ids = request.form.getlist('batch_id[]')
            batch_numbers = request.form.getlist('batch_number[]')
            distributor_names = request.form.getlist('distributor_name[]')
            receipt_dates = request.form.getlist('receipt_date[]')
            initial_qtys = request.form.getlist('initial_qty[]')
            remaining_qtys = request.form.getlist('remaining_qty[]')
            delete_batch_ids = request.form.getlist('delete_batch_id[]')

            # Calculate total stock from batches or form
            if remaining_qtys:
                stock = sum(int(q) if q.isdigit() else 0 for q in remaining_qtys)
            else:
                stock = max(0, int(request.form.get('stock', product.p_stock or 0)))

            if not name or price < 0 or stock < 0:
                flash('Please provide valid product details.', 'error')
                return redirect(url_for('seller_product_detail', product_id=product.p_id))

            # Always save / update the original product record
            product.p_name = name
            product.p_brand = brand
            product.p_price = price
            product.p_description = description

            # Delete any marked batches
            for del_id in delete_batch_ids:
                if del_id:
                    del_b = ProductBatch.query.filter_by(batch_id=del_id, s_id=session['user_id']).first()
                    if del_b:
                        db.session.delete(del_b)
            db.session.flush()

            # Process batch updates & additions
            if batch_ids:
                for i in range(len(batch_ids)):
                    b_id = batch_ids[i].strip()
                    b_num = batch_numbers[i].strip() if i < len(batch_numbers) else ''
                    b_dist = distributor_names[i].strip() if i < len(distributor_names) else ''
                    b_date_str = receipt_dates[i].strip() if i < len(receipt_dates) else ''
                    b_init = int(initial_qtys[i]) if i < len(initial_qtys) and initial_qtys[i].isdigit() else 0
                    b_rem = int(remaining_qtys[i]) if i < len(remaining_qtys) and remaining_qtys[i].isdigit() else 0
                    b_rem = min(b_init, max(0, b_rem))

                    b_date = date.today()
                    if b_date_str:
                        try: b_date = datetime.strptime(b_date_str, '%Y-%m-%d').date()
                        except Exception: b_date = date.today()

                    if b_id and not b_id.startswith('NEW_'):
                        existing_b = ProductBatch.query.filter_by(batch_id=b_id, s_id=session['user_id']).first()
                        if existing_b:
                            if b_num: existing_b.batch_number = b_num
                            if b_dist: existing_b.distributor_name = b_dist
                            existing_b.receipt_date = b_date
                            existing_b.initial_qty = b_init
                            existing_b.remaining_qty = b_rem
                    elif b_num:
                        new_b = ProductBatch(
                            batch_id=f"BTH_{product.p_id}_{uuid.uuid4().hex[:8]}",
                            batch_number=b_num,
                            p_id=product.p_id,
                            receipt_date=b_date,
                            initial_qty=b_init,
                            remaining_qty=b_rem,
                            distributor_name=b_dist or 'Primary Vendor',
                            s_id=session['user_id']
                        )
                        db.session.add(new_b)

                db.session.flush()
                all_b = ProductBatch.query.filter_by(p_id=product.p_id, s_id=session['user_id']).all()
                product.p_stock = sum(b.remaining_qty for b in all_b)
            else:
                product.p_stock = stock

            db.session.commit()
            log_activity('product_updated', f'Updated product "{name}" ({product.p_id})')
            flash('Product details updated successfully!', 'success')
            return_to = request.form.get('return_to', '').strip()
            if return_to and return_to.startswith('/') and not return_to.startswith('//') and not return_to.startswith('/login') and not return_to.startswith('/logout'):
                return redirect(return_to)
            return redirect(url_for('seller_product_detail', product_id=product.p_id))
        except Exception as e:
            db.session.rollback()
            flash(f'Failed to save product: {str(e)}', 'error')
            return redirect(url_for('seller_product_detail', product_id=product.p_id))

    # GET: fetch customers who recently bought this product
    recent_customers = (
        db.session.query(
            Customer.c_id.label('id'),
            Customer.c_name.label('name'),
            Customer.c_email.label('email'),
            Customer.c_phone_no.label('phone'),
            Customer.c_address.label('address'),
            func.max(Invoice.invoice_datetime).label('last_purchase_date'),
            func.sum(InvoiceItem.item_quantity).label('total_qty'),
            func.count(distinct(Invoice.invoice_no)).label('invoice_count'),
            func.sum(InvoiceItem.item_quantity * Product.p_price - InvoiceItem.discount).label('total_spent')
        )
        .join(Invoice, Invoice.c_id == Customer.c_id)
        .join(InvoiceItem, InvoiceItem.invoice_no == Invoice.invoice_no)
        .join(Product, Product.p_id == InvoiceItem.p_id)
        .filter(
            InvoiceItem.p_id == product_id,
            Invoice.s_id == session['user_id']
        )
        .group_by(Customer.c_id, Customer.c_name, Customer.c_email, Customer.c_phone_no, Customer.c_address)
        .order_by(desc('last_purchase_date'))
        .all()
    )

    # GET: invoices where this product was recently bought
    recent_invoices = (
        db.session.query(
            Invoice.invoice_no.label('id'),
            Invoice.invoice_datetime.label('date'),
            Invoice.status.label('status'),
            Customer.c_name.label('customer_name'),
            Customer.c_id.label('customer_id'),
            InvoiceItem.item_quantity.label('quantity'),
            Product.p_price.label('unit_price'),
            (InvoiceItem.item_quantity * Product.p_price - InvoiceItem.discount).label('item_total')
        )
        .join(Invoice, Invoice.invoice_no == InvoiceItem.invoice_no)
        .join(Customer, Customer.c_id == Invoice.c_id)
        .join(Product, Product.p_id == InvoiceItem.p_id)
        .filter(
            InvoiceItem.p_id == product_id,
            Invoice.s_id == session['user_id']
        )
        .order_by(Invoice.invoice_datetime.desc())
        .all()
    )

    # Fetch batch inventory for this product
    batches = ProductBatch.query.filter_by(p_id=product_id, s_id=session['user_id']).order_by(ProductBatch.receipt_date.desc()).all()
    if not batches:
        batches = seed_initial_product_batches(product)

    # Query distinct existing brands from all products in the database
    raw_brands = [
        b[0].strip() for b in db.session.query(distinct(Product.p_brand))
        .filter(Product.p_brand.isnot(None), Product.p_brand != '').all() if b[0] and b[0].strip()
    ]
    seen_brands = set()
    existing_brands = []
    for b in raw_brands:
        if b.lower() not in seen_brands:
            seen_brands.add(b.lower())
            existing_brands.append(b)

    if product.p_brand and product.p_brand.strip() and product.p_brand.strip().lower() not in seen_brands:
        existing_brands.append(product.p_brand.strip())
        seen_brands.add(product.p_brand.strip().lower())

    existing_brands.sort(key=lambda s: s.lower())

    is_edit = request.args.get('edit') in ('true', '1')

    return render_template(
        'seller/product_detail.html',
        product=product,
        batches=batches,
        existing_brands=existing_brands,
        is_edit=is_edit,
        recent_customers=recent_customers,
        recent_invoices=recent_invoices
    )

def seed_initial_product_batches(product):
    try:
        from datetime import date, timedelta
        distributors = [
            'Apex Electronics Distribution Ltd.',
            'Supertron Infotech Logistics',
            'Redington Global Supplies',
            'Ingram Micro Hardware Corp.',
            'Sysnet Global Distribution'
        ]
        dist1 = distributors[abs(hash(product.p_id)) % len(distributors)]
        dist2 = distributors[(abs(hash(product.p_id)) + 1) % len(distributors)]
        
        stock = max(0, product.p_stock or 0)
        stock1 = (stock * 3) // 5
        stock2 = stock - stock1
        
        batch1 = ProductBatch(
            batch_id=f"BTH_{product.p_id}_01",
            batch_number=f"LOT-{product.p_id}-B1",
            p_id=product.p_id,
            receipt_date=date.today() - timedelta(days=12),
            initial_qty=max(stock1 + 15, 20),
            remaining_qty=stock1,
            distributor_name=dist1,
            s_id=product.s_id
        )
        batch2 = ProductBatch(
            batch_id=f"BTH_{product.p_id}_02",
            batch_number=f"LOT-{product.p_id}-B2",
            p_id=product.p_id,
            receipt_date=date.today() - timedelta(days=38),
            initial_qty=max(stock2 + 25, 30),
            remaining_qty=stock2,
            distributor_name=dist2,
            s_id=product.s_id
        )
        db.session.add(batch1)
        db.session.add(batch2)
        db.session.commit()
        return [batch1, batch2]
    except Exception as e:
        db.session.rollback()
        print(f"Error seeding initial batches for {product.p_id}: {e}")
        return []

@app.route('/seller/products/batch/update_stock/<batch_id>', methods=['POST'])
@login_required
@role_required('seller')
def update_batch_stock(batch_id):
    batch = ProductBatch.query.filter_by(batch_id=batch_id, s_id=session['user_id']).first()
    if not batch:
        return jsonify({'success': False, 'error': 'Batch not found'}), 404

    data = request.get_json(silent=True) or request.form
    delta = data.get('delta')
    if delta is None:
        return jsonify({'success': False, 'error': 'No delta provided'}), 400

    try:
        delta_val = int(delta)
        max_allowed = batch.initial_qty if (batch.initial_qty is not None and batch.initial_qty >= 0) else 999999
        new_batch_qty = min(max_allowed, max(0, batch.remaining_qty + delta_val))
        batch.remaining_qty = new_batch_qty

        # Synchronize total product stock
        product = Product.query.filter_by(p_id=batch.p_id, s_id=session['user_id']).first()
        if product:
            all_batches = ProductBatch.query.filter_by(p_id=product.p_id, s_id=session['user_id']).all()
            total_stock = sum(b.remaining_qty for b in all_batches)
            product.p_stock = total_stock

        db.session.commit()
        return jsonify({
            'success': True,
            'batch_id': batch.batch_id,
            'remaining_qty': batch.remaining_qty,
            'initial_qty': batch.initial_qty,
            'total_stock': product.p_stock if product else 0,
            'p_id': batch.p_id
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/seller/products/<product_id>/batch/add', methods=['POST'])
@login_required
@role_required('seller')
def add_product_batch(product_id):
    product = Product.query.filter_by(p_id=product_id, s_id=session['user_id']).first()
    is_ajax = request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.content_type == 'application/json'
    if not product:
        if is_ajax:
            return jsonify({'success': False, 'error': 'Product not found'}), 404
        flash('Product not found', 'error')
        return redirect(url_for('seller_products'))

    data = request.get_json(silent=True) or request.form
    batch_number = data.get('batch_number', '').strip()
    distributor_name = data.get('distributor_name', '').strip()
    receipt_date_str = data.get('receipt_date', '').strip()
    initial_qty_val = data.get('initial_qty', '0')
    remaining_qty_val = data.get('remaining_qty', '0')

    try:
        import uuid
        from datetime import datetime, date
        if not batch_number:
            batch_number = f"LOT-{product.p_id}-{uuid.uuid4().hex[:4].upper()}"
        if not distributor_name:
            distributor_name = "Primary Vendor"

        if receipt_date_str:
            receipt_date = datetime.strptime(receipt_date_str, '%Y-%m-%d').date()
        else:
            receipt_date = date.today()

        initial_qty = max(0, int(initial_qty_val))
        remaining_qty = max(0, int(remaining_qty_val))
        if remaining_qty > initial_qty:
            initial_qty = remaining_qty

        batch_id = f"BTH_{product.p_id}_{uuid.uuid4().hex[:8]}"
        new_batch = ProductBatch(
            batch_id=batch_id,
            batch_number=batch_number,
            p_id=product.p_id,
            receipt_date=receipt_date,
            initial_qty=initial_qty,
            remaining_qty=remaining_qty,
            distributor_name=distributor_name,
            s_id=session['user_id']
        )
        db.session.add(new_batch)
        db.session.flush()

        # Recalculate total product stock
        all_batches = ProductBatch.query.filter_by(p_id=product.p_id, s_id=session['user_id']).all()
        product.p_stock = sum(b.remaining_qty for b in all_batches)
        db.session.commit()
        log_activity('batch_added', f'Added batch {batch_number} for product {product.p_name}')

        if is_ajax:
            return jsonify({
                'success': True,
                'batch': new_batch.to_dict(),
                'total_stock': product.p_stock
            })
        flash(f'Batch {batch_number} added successfully!', 'success')
        return redirect(url_for('seller_product_detail', product_id=product.p_id))
    except Exception as e:
        db.session.rollback()
        if is_ajax:
            return jsonify({'success': False, 'error': str(e)}), 500
        flash(f'Failed to add batch: {str(e)}', 'error')
        return redirect(url_for('seller_product_detail', product_id=product.p_id))

@app.route('/seller/products/batch/edit/<batch_id>', methods=['POST'])
@login_required
@role_required('seller')
def edit_product_batch(batch_id):
    batch = ProductBatch.query.filter_by(batch_id=batch_id, s_id=session['user_id']).first()
    is_ajax = request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.content_type == 'application/json'
    if not batch:
        if is_ajax:
            return jsonify({'success': False, 'error': 'Batch not found'}), 404
        flash('Batch not found', 'error')
        return redirect(url_for('seller_products'))

    data = request.get_json(silent=True) or request.form
    batch_number = data.get('batch_number', '').strip()
    distributor_name = data.get('distributor_name', '').strip()
    receipt_date_str = data.get('receipt_date', '').strip()
    initial_qty_val = data.get('initial_qty')
    remaining_qty_val = data.get('remaining_qty')

    try:
        from datetime import datetime
        if batch_number:
            batch.batch_number = batch_number
        if distributor_name:
            batch.distributor_name = distributor_name
        if receipt_date_str:
            batch.receipt_date = datetime.strptime(receipt_date_str, '%Y-%m-%d').date()
        if initial_qty_val is not None:
            batch.initial_qty = max(0, int(initial_qty_val))
        if remaining_qty_val is not None:
            batch.remaining_qty = max(0, int(remaining_qty_val))
        if batch.remaining_qty > batch.initial_qty:
            batch.initial_qty = batch.remaining_qty

        # Recalculate total product stock
        product = Product.query.filter_by(p_id=batch.p_id, s_id=session['user_id']).first()
        if product:
            all_batches = ProductBatch.query.filter_by(p_id=product.p_id, s_id=session['user_id']).all()
            product.p_stock = sum(b.remaining_qty for b in all_batches)

        db.session.commit()
        log_activity('batch_updated', f'Updated batch {batch.batch_number}')

        if is_ajax:
            return jsonify({
                'success': True,
                'batch': batch.to_dict(),
                'total_stock': product.p_stock if product else 0
            })
        flash('Batch details updated successfully!', 'success')
        return redirect(url_for('seller_product_detail', product_id=batch.p_id))
    except Exception as e:
        db.session.rollback()
        if is_ajax:
            return jsonify({'success': False, 'error': str(e)}), 500
        flash(f'Failed to update batch: {str(e)}', 'error')
        return redirect(url_for('seller_product_detail', product_id=batch.p_id))

@app.route('/seller/products/batch/delete/<batch_id>', methods=['POST', 'DELETE'])
@login_required
@role_required('seller')
def delete_product_batch(batch_id):
    batch = ProductBatch.query.filter_by(batch_id=batch_id, s_id=session['user_id']).first()
    is_form_nav = request.form and 'redirect' in request.form
    if not batch:
        if not is_form_nav:
            return jsonify({'success': False, 'error': 'Batch not found'}), 404
        flash('Batch not found', 'error')
        return redirect(url_for('seller_products'))

    product_id = batch.p_id
    batch_num = batch.batch_number
    try:
        db.session.delete(batch)
        db.session.flush()

        product = Product.query.filter_by(p_id=product_id, s_id=session['user_id']).first()
        if product:
            all_batches = ProductBatch.query.filter_by(p_id=product.p_id, s_id=session['user_id']).all()
            product.p_stock = sum(b.remaining_qty for b in all_batches)

        db.session.commit()
        log_activity('batch_deleted', f'Deleted batch {batch_num}')

        if not is_form_nav:
            return jsonify({
                'success': True,
                'batch_id': batch_id,
                'total_stock': product.p_stock if product else 0
            })
        flash(f'Batch {batch_num} deleted successfully!', 'success')
        return redirect(url_for('seller_product_detail', product_id=product_id))
    except Exception as e:
        db.session.rollback()
        if not is_form_nav:
            return jsonify({'success': False, 'error': str(e)}), 500
        flash(f'Failed to delete batch: {str(e)}', 'error')
        return redirect(url_for('seller_product_detail', product_id=product_id))

@app.route('/seller/products/update_stock/<product_id>', methods=['POST'])
@login_required
@role_required('seller')
def update_product_stock(product_id):
    product = Product.query.filter_by(p_id=product_id, s_id=session['user_id']).first()
    if not product:
        return jsonify({'success': False, 'error': 'Product not found'}), 404
    
    data = request.get_json(silent=True) or request.form
    delta = data.get('delta')
    new_stock = data.get('stock')
    
    if delta is not None:
        try:
            delta_val = int(delta)
            product.p_stock = max(0, product.p_stock + delta_val)
        except (ValueError, TypeError):
            return jsonify({'success': False, 'error': 'Invalid delta'}), 400
    elif new_stock is not None:
        try:
            stock_val = int(new_stock)
            product.p_stock = max(0, stock_val)
        except (ValueError, TypeError):
            return jsonify({'success': False, 'error': 'Invalid stock value'}), 400
    else:
        return jsonify({'success': False, 'error': 'No delta or stock provided'}), 400

    try:
        db.session.commit()
        return jsonify({
            'success': True,
            'p_id': product.p_id,
            'new_stock': product.p_stock,
            'is_low_stock': product.p_stock < 10
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/seller/products/delete/<product_id>')
@login_required
@role_required('seller')
def delete_product(product_id):
    try:
        product = Product.query.filter_by(p_id=product_id, s_id=session['user_id']).first()
        if not product:
            flash('Product not found', 'error')
            return redirect(url_for('seller_products'))
        
        # Check if product is referenced in any invoice items
        invoice_items = InvoiceItem.query.filter_by(p_id=product_id).all()
        if invoice_items:
            flash(f'Cannot delete product "{product.p_name}" because it is referenced in {len(invoice_items)} invoice(s). Please delete the invoices first.', 'error')
            return redirect(url_for('seller_products'))
        
        db.session.delete(product)
        db.session.commit()
        flash('Product deleted successfully!', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Failed to delete product: {str(e)}', 'error')
    
    return redirect(url_for('seller_products'))

@app.route('/seller/products/bulk_delete', methods=['POST'])
@login_required
@role_required('seller')
def bulk_delete_products():
    try:
        product_ids = request.form.getlist('product_ids')
        if not product_ids:
            flash('No products selected for deletion.', 'warning')
            return redirect(url_for('seller_products'))
        
        deleted_count = 0
        skipped_names = []
        for pid in product_ids:
            product = Product.query.filter_by(p_id=pid, s_id=session['user_id']).first()
            if not product:
                continue
            
            # Check if product is referenced in any invoice items
            invoice_items = InvoiceItem.query.filter_by(p_id=pid).all()
            if invoice_items:
                skipped_names.append(product.p_name)
                continue
            
            db.session.delete(product)
            deleted_count += 1
        
        db.session.commit()
        
        if deleted_count > 0:
            flash(f'Successfully deleted {deleted_count} product(s)!', 'success')
        if skipped_names:
            flash(f'{len(skipped_names)} product(s) could not be deleted because they are referenced in invoices: {", ".join(skipped_names[:5])}', 'warning')
        if deleted_count == 0 and not skipped_names:
            flash('No products could be deleted.', 'error')
            
    except Exception as e:
        db.session.rollback()
        flash(f'Failed to delete products: {str(e)}', 'error')
        
    return redirect(url_for('seller_products'))

@app.route('/api/products/add', methods=['POST'])
@login_required
@role_required('seller')
def api_add_product():
    """API endpoint to add a product from invoice creation page"""
    try:
        data = request.json
        name = data.get('name')
        brand = data.get('brand', '').strip()
        price = Decimal(data.get('price', 0))
        description = data.get('description', '')
        stock = int(data.get('stock', 0))
        
        if not name or price <= 0:
            return jsonify({'success': False, 'error': 'Invalid product data'}), 400
        
        # Generate product ID safely
        product_id = generate_next_product_id()
        
        new_product = Product(
            p_id=product_id,
            p_name=name,
            p_brand=brand,
            p_price=price,
            p_description=description,
            p_stock=stock,
            s_id=session['user_id']
        )
        
        db.session.add(new_product)
        db.session.commit()
        
        # Log activity
        log_activity('product_added', f'Added new product "{name}" from invoice creation')
        
        return jsonify({
            'success': True,
            'product': new_product.to_dict()
        })
        
    except Exception:
        db.session.rollback()
        return jsonify({'success': False, 'error': 'Internal server error'}), 500

@app.route('/seller/customers')
@login_required
@role_required('seller')
def seller_customers():
    try:
        # Universal search query
        q = request.args.get('q', '').strip()
        # Specific filters
        name_q = request.args.get('name', '').strip()
        email_q = request.args.get('email', '').strip()
        phone_q = request.args.get('phone', '').strip()
        address_q = request.args.get('address', '').strip()
        
        # Verify session has user_id
        if 'user_id' not in session:
            flash('Session expired. Please log in again.', 'error')
            return redirect(url_for('login'))
        
        # Get customers created by this seller only (s_id must match) and are synced
        base = Customer.query.filter(Customer.s_id == session['user_id'], Customer.is_synced == True)
        
        if q:
            base = base.filter(
                db.or_(
                    Customer.c_id.ilike(f"%{q}%"),
                    Customer.c_name.ilike(f"%{q}%"),
                    Customer.c_email.ilike(f"%{q}%"),
                    Customer.c_phone_no.ilike(f"%{q}%"),
                    Customer.c_address.ilike(f"%{q}%")
                )
            )

        if name_q:
            base = base.filter(Customer.c_name.ilike(f"%{name_q}%"))
        if email_q:
            base = base.filter(Customer.c_email.ilike(f"%{email_q}%"))
        if phone_q:
            base = base.filter(Customer.c_phone_no.ilike(f"%{phone_q}%"))
        if address_q:
            base = base.filter(Customer.c_address.ilike(f"%{address_q}%"))
        
        customers = base.order_by(Customer.c_name.asc()).all()
        return render_template(
            'seller/customers.html', 
            customers=customers, 
            q=q,
            name_q=name_q,
            email_q=email_q,
            phone_q=phone_q,
            address_q=address_q
        )
    except Exception as e:
        # Log error but don't break the page
        print(f"Error in seller_customers route: {e}")
        import traceback
        traceback.print_exc()
        flash('An error occurred while loading customers. Please try again.', 'error')
        return render_template('seller/customers.html', customers=[], q='', name_q='', email_q='', phone_q='', address_q='')

@app.route('/seller/customers/<customer_id>/invoices')
@login_required
@role_required('seller')
def view_customer_invoices(customer_id):
    # Verify customer belongs to this seller
    customer = Customer.query.filter_by(c_id=customer_id, s_id=session['user_id']).first()
    
    if not customer:
        flash('Customer not found or access denied', 'error')
        return redirect(url_for('seller_customers'))
    
    invoices = Invoice.query.filter_by(c_id=customer_id, s_id=session['user_id']).order_by(Invoice.invoice_datetime.desc()).all()
    
    # Precompute AI summaries
    for inv in invoices:
        inv.ai_summary = ai_service.generate_invoice_summary(inv)
        
    return render_template('seller/customer_invoices.html', customer=customer, invoices=invoices)

@app.route('/seller/customers/add', methods=['POST'])
@login_required
@role_required('seller')
def add_customer():
    try:
        name = request.form['name']
        email = request.form['email']
        phone = request.form['phone']
        address = request.form['address']
        
        # Check if customer email already exists
        existing_customer = Customer.query.filter_by(c_email=email).first()
        if existing_customer:
            flash('Customer with this email already exists', 'error')
            return redirect(url_for('seller_customers'))
        
        # Generate customer ID safely
        customer_id = generate_next_customer_id()
        
        # Create new customer
        customer = Customer(
            c_id=customer_id,
            c_name=name,
            c_email=email,
            c_phone_no=phone,
            c_address=address,
            password='',  # Avoid DB default issues
            s_id=session['user_id']  # Track which seller created this customer
        )
        db.session.add(customer)
        db.session.commit()
        
        # Log activity
        log_activity('customer_created', f'Created new customer "{name}"')
        
        flash('Customer added successfully!', 'success')
        return redirect(url_for('seller_customers'))

    except Exception:
        db.session.rollback()
        flash('Failed to add customer', 'error')
        return redirect(url_for('seller_customers'))

@app.route('/seller/customers/edit/<customer_id>', methods=['GET', 'POST'])
@login_required
@role_required('seller')
def edit_customer(customer_id):
    # Verify customer belongs to this seller
    customer = Customer.query.filter_by(c_id=customer_id, s_id=session['user_id']).first()
    
    if not customer:
        flash('Customer not found or access denied', 'error')
        return redirect(url_for('seller_customers'))
    
    if request.method == 'POST':
        try:
            # Check if email changed and if new email already exists
            new_email = request.form['email']
            if new_email != customer.c_email:
                existing_customer = Customer.query.filter_by(c_email=new_email).first()
                if existing_customer:
                    flash('Customer with this email already exists', 'error')
                    return redirect(url_for('edit_customer', customer_id=customer_id))
            
            customer.c_name = request.form['name']
            customer.c_email = new_email
            customer.c_phone_no = request.form['phone']
            customer.c_address = request.form['address']
            
            db.session.commit()
            
            # Log activity
            log_activity('customer_updated', f'Updated customer "{customer.c_name}"')
            
            flash('Customer updated successfully!', 'success')
            return redirect(url_for('seller_customers'))
            
        except Exception as e:
            db.session.rollback()
            flash(f'Failed to update customer: {str(e)}', 'error')
    
    return render_template('seller/edit_customer.html', customer=customer)

@app.route('/seller/customers/delete/<customer_id>')
@login_required
@role_required('seller')
def delete_customer(customer_id):
    try:
        # Verify customer belongs to this seller
        customer = Customer.query.filter_by(c_id=customer_id, s_id=session['user_id']).first()
        
        if not customer:
            flash('Customer not found or access denied', 'error')
            return redirect(url_for('seller_customers'))
        
        # Check if customer has invoices
        invoices = Invoice.query.filter_by(c_id=customer_id, s_id=session['user_id']).all()
        if invoices:
            flash(f'Cannot delete customer "{customer.c_name}" because they have {len(invoices)} invoice(s). Please delete or update the invoices first.', 'error')
            return redirect(url_for('seller_customers'))
        
        # Log activity before deletion
        log_activity('customer_deleted', f'Deleted customer "{customer.c_name}"')
        
        db.session.delete(customer)
        db.session.commit()
        flash('Customer deleted successfully!', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Failed to delete customer: {str(e)}', 'error')
    
    return redirect(url_for('seller_customers'))

@app.route('/seller/customers/bulk_delete', methods=['POST'])
@login_required
@role_required('seller')
def bulk_delete_customers():
    try:
        customer_ids = request.form.getlist('customer_ids')
        if not customer_ids:
            flash('No customers selected for deletion.', 'warning')
            return redirect(url_for('seller_customers'))
        
        deleted_count = 0
        skipped_names = []
        for cid in customer_ids:
            customer = Customer.query.filter_by(c_id=cid, s_id=session['user_id']).first()
            if not customer:
                continue
            
            # Check if customer has invoices
            invoices = Invoice.query.filter_by(c_id=cid, s_id=session['user_id']).all()
            if invoices:
                skipped_names.append(customer.c_name)
                continue
            
            log_activity('customer_deleted', f'Deleted customer "{customer.c_name}"')
            db.session.delete(customer)
            deleted_count += 1
            
        db.session.commit()
        
        if deleted_count > 0:
            flash(f'Successfully deleted {deleted_count} customer(s)!', 'success')
        if skipped_names:
            flash(f'{len(skipped_names)} customer(s) could not be deleted because they have associated invoices: {", ".join(skipped_names[:5])}', 'warning')
        if deleted_count == 0 and not skipped_names:
            flash('No matching customers found to delete.', 'error')
            
    except Exception as e:
        db.session.rollback()
        flash(f'Failed to delete customers: {str(e)}', 'error')
        
    return redirect(url_for('seller_customers'))

@app.route('/admin')
@login_required
@role_required('admin')
def admin_dashboard():
    """Admin dashboard to manage all sellers"""
    sellers = Seller.query.order_by(Seller.s_name.asc()).all()
    
    # Get statistics
    total_sellers = Seller.query.count()
    total_customers = Customer.query.count()
    total_products = Product.query.count()
    total_invoices = Invoice.query.count()
    
    stats = {
        'total_sellers': total_sellers,
        'total_customers': total_customers,
        'total_products': total_products,
        'total_invoices': total_invoices
    }
    
    return render_template('admin/dashboard.html', sellers=sellers, stats=stats)

@app.route('/admin/sellers')
@login_required
@role_required('admin')
def admin_sellers():
    """List all sellers"""
    sellers = Seller.query.order_by(Seller.s_name.asc()).all()
    return render_template('admin/sellers.html', sellers=sellers)

@app.route('/admin/sellers/<seller_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def admin_edit_seller(seller_id):
    """Edit seller details"""
    seller = db.session.get(Seller, seller_id)
    if not seller:
        flash('Seller not found', 'error')
        return redirect(url_for('admin_sellers'))
    
    if request.method == 'POST':
        try:
            seller.s_name = request.form.get('name', seller.s_name)
            seller.s_email = request.form.get('email', seller.s_email)
            seller.s_phone = request.form.get('phone', seller.s_phone)
            seller.s_address = request.form.get('address', seller.s_address)
            
            # Update password if provided
            new_password = request.form.get('password', '').strip()
            if new_password:
                seller.set_password(new_password)
            
            db.session.commit()
            flash('Seller updated successfully', 'success')
            return redirect(url_for('admin_sellers'))
        except Exception as e:
            db.session.rollback()
            flash(f'Failed to update seller: {str(e)}', 'error')
    
    return render_template('admin/edit_seller.html', seller=seller)

@app.route('/admin/sellers/<seller_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def admin_delete_seller(seller_id):
    """Delete a seller"""
    try:
        seller = db.session.get(Seller, seller_id)
        if not seller:
            flash('Seller not found', 'error')
            return redirect(url_for('admin_sellers'))
        
        db.session.delete(seller)
        db.session.commit()
        flash('Seller deleted successfully', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Failed to delete seller: {str(e)}', 'error')
    
    return redirect(url_for('admin_sellers'))

@app.route('/seller/customer-analytics')
@login_required
@role_required('seller')
def customer_analytics():
    """Customer analytics: rich metrics, charts data, and AI insights"""
    
    start_date_str = request.args.get('start_date', '').strip()
    end_date_str = request.args.get('end_date', '').strip()
    
    # Parse dates
    start_dt = None
    end_dt_inclusive = None
    if start_date_str:
        try:
            start_dt = datetime.strptime(start_date_str, '%Y-%m-%d')
        except ValueError:
            pass
    if end_date_str:
        try:
            end_dt = datetime.strptime(end_date_str, '%Y-%m-%d')
            end_dt_inclusive = end_dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        except ValueError:
            pass

    # Query all invoices for this seller in date range
    invoice_query = Invoice.query.filter(
        Invoice.s_id == session['user_id'],
        Invoice.is_bill == False
    )
    if start_dt:
        invoice_query = invoice_query.filter(Invoice.invoice_datetime >= start_dt)
    if end_dt_inclusive:
        invoice_query = invoice_query.filter(Invoice.invoice_datetime <= end_dt_inclusive)
    
    invoices = invoice_query.all()
    
    # KPIs calculation
    total_invoices_count = len(invoices)
    total_invoiced_value = float(sum(inv.amount for inv in invoices))
    total_revenue_collected = float(sum(inv.amount for inv in invoices if inv.status == 'paid'))
    total_revenue_outstanding = float(sum(inv.amount for inv in invoices if inv.status in ['pending', 'overdue']))
    
    payment_collection_rate = (total_revenue_collected / total_invoiced_value * 100) if total_invoiced_value > 0 else 0.0
    average_invoice_value = (total_invoiced_value / total_invoices_count) if total_invoices_count > 0 else 0.0
    
    status_counts = {
        'paid': sum(1 for inv in invoices if inv.status == 'paid'),
        'pending': sum(1 for inv in invoices if inv.status == 'pending'),
        'overdue': sum(1 for inv in invoices if inv.status == 'overdue')
    }
    
    # Monthly sales & revenue trend
    # Group invoices by YYYY-MM
    monthly_data = {}
    for inv in invoices:
        if inv.invoice_datetime:
            month_str = inv.invoice_datetime.strftime('%Y-%m')
            if month_str not in monthly_data:
                monthly_data[month_str] = {'invoiced': 0.0, 'collected': 0.0}
            amount = float(inv.amount)
            monthly_data[month_str]['invoiced'] += amount
            if inv.status == 'paid':
                monthly_data[month_str]['collected'] += amount
                
    # Sort months chronologically
    sorted_months = sorted(monthly_data.keys())
    chart_months = sorted_months
    chart_invoiced = [monthly_data[m]['invoiced'] for m in sorted_months]
    chart_collected = [monthly_data[m]['collected'] for m in sorted_months]
    
    # Top 5 Customers
    customer_spent = {}
    customer_invoice_count = {}
    for inv in invoices:
        c_id = inv.c_id
        if c_id:
            customer_spent[c_id] = customer_spent.get(c_id, 0.0) + float(inv.amount)
            customer_invoice_count[c_id] = customer_invoice_count.get(c_id, 0) + 1
            
    # Load all customers of this seller
    all_customers = Customer.query.filter_by(s_id=session['user_id'], is_synced=True).all()
    customer_dict = {c.c_id: c for c in all_customers}
    
    top_customers_list = []
    for c_id, spent in customer_spent.items():
        c = customer_dict.get(c_id)
        if c:
            top_customers_list.append({
                'id': c.c_id,
                'name': c.c_name,
                'email': c.c_email,
                'spent': spent,
                'invoices_count': customer_invoice_count[c_id]
            })
    # Sort by spent descending
    top_customers_list.sort(key=lambda x: x['spent'], reverse=True)
    top_5_customers = top_customers_list[:5]
    
    # Top 5 Selling Products
    # Query invoice items for these invoices
    invoice_nos = [inv.invoice_no for inv in invoices]
    invoice_items = InvoiceItem.query.filter(InvoiceItem.invoice_no.in_(invoice_nos)).all() if invoice_nos else []
    
    product_revenue = {}
    product_qty = {}
    for item in invoice_items:
        p_id = item.p_id
        if p_id:
            product_revenue[p_id] = product_revenue.get(p_id, 0.0) + float(item.total)
            product_qty[p_id] = product_qty.get(p_id, 0) + item.item_quantity
            
    # Load products
    all_products = Product.query.filter_by(s_id=session['user_id'], is_synced=True).all()
    product_dict = {p.p_id: p for p in all_products}
    
    product_sales_list = []
    for p_id, revenue in product_revenue.items():
        p = product_dict.get(p_id)
        if p:
            product_sales_list.append({
                'id': p.p_id,
                'name': p.p_name,
                'revenue': revenue,
                'quantity': product_qty[p_id]
            })
    product_sales_list.sort(key=lambda x: x['revenue'], reverse=True)
    top_5_products = product_sales_list[:5]
    
    # Detailed Customers Receivables Table (includes 0 spent)
    customers_table = []
    for c in all_customers:
        c_invoices = [inv for inv in invoices if inv.c_id == c.c_id]
        c_spent = sum(float(inv.amount) for inv in c_invoices)
        c_paid = sum(float(inv.amount) for inv in c_invoices if inv.status == 'paid')
        c_outstanding = sum(float(inv.amount) for inv in c_invoices if inv.status in ['pending', 'overdue'])
        c_count = len(c_invoices)
        c_rate = (c_paid / c_spent * 100) if c_spent > 0 else 100.0
        
        customers_table.append({
            'id': c.c_id,
            'name': c.c_name,
            'email': c.c_email,
            'phone': c.c_phone_no,
            'invoices_count': c_count,
            'total_spent': c_spent,
            'total_paid': c_paid,
            'total_outstanding': c_outstanding,
            'collection_rate': c_rate
        })
    # Sort by total spent descending
    customers_table.sort(key=lambda x: x['total_spent'], reverse=True)
    
    # Most / Least categories for legacy template variables (compatibility)
    most_invoices = None
    least_invoices = None
    most_purchased = None
    least_purchased = None
    
    if top_customers_list:
        # Most invoices
        top_by_count = sorted(top_customers_list, key=lambda x: x['invoices_count'], reverse=True)
        most_invoices_data = top_by_count[0]
        most_invoices = customer_dict.get(most_invoices_data['id'])
        if most_invoices:
            # Attach invoice_count attribute dynamically
            most_invoices.invoice_count = most_invoices_data['invoices_count']
            
        # Most purchased
        most_purchased_data = top_customers_list[0]
        most_purchased = customer_dict.get(most_purchased_data['id'])
        if most_purchased:
            # Attach total_purchased attribute dynamically
            most_purchased.total_purchased = most_purchased_data['spent']
            
    if customers_table:
        # Least invoices
        least_by_count = sorted(customers_table, key=lambda x: x['invoices_count'])
        least_invoices_data = least_by_count[0]
        least_invoices = customer_dict.get(least_invoices_data['id'])
        if least_invoices:
            least_invoices.invoice_count = least_invoices_data['invoices_count']
            
        # Least purchased
        least_by_spent = sorted(customers_table, key=lambda x: x['total_spent'])
        least_purchased_data = least_by_spent[0]
        least_purchased = customer_dict.get(least_purchased_data['id'])
        if least_purchased:
            least_purchased.total_purchased = least_purchased_data['total_spent']
            
    # AI insights generator
    ai_insights = []
    if total_invoiced_value > 0:
        if top_5_customers:
            top_c = top_5_customers[0]
            top_c_pct = (top_c['spent'] / total_invoiced_value) * 100
            ai_insights.append(f"🎯 **Customer Concentration**: {top_c['name']} is your top client, contributing **₹{top_c['spent']:.2f}** ({top_c_pct:.1f}%) of your total invoiced value.")
        
        outstanding_pct = (total_revenue_outstanding / total_invoiced_value) * 100
        if outstanding_pct > 30:
            ai_insights.append(f"⚠️ **Cash Flow Warning**: **{outstanding_pct:.1f}%** of your invoiced value (₹{total_revenue_outstanding:.2f}) is outstanding. Consider sending friendly payment reminders.")
        elif outstanding_pct > 0:
            ai_insights.append(f"💡 **Collection Status**: Your collection rate is healthy at **{payment_collection_rate:.1f}%**. Remaining outstanding is **₹{total_revenue_outstanding:.2f}**.")
        else:
            ai_insights.append("🎉 **Perfect Collection!** You have collected 100% of your invoiced revenue for this period.")
            
        if top_5_products:
            top_p = top_5_products[0]
            ai_insights.append(f"📦 **Best Seller**: Your top product by revenue is **{top_p['name']}**, generating **₹{top_p['revenue']:.2f}** over **{top_p['quantity']}** units sold.")
    else:
        ai_insights.append("📊 **No Data**: There is no sales data for the selected period. Create invoices to generate business insights!")

    # Parse double asterisks to strong tags to avoid raw markdown symbols displaying in HTML
    import re
    rendered_insights = [re.sub(r'\*\*(.*?)\*\*', r'<strong>\1</strong>', ins) for ins in ai_insights]

    return render_template(
        'seller/customer_analytics.html',
        most_invoices=most_invoices,
        least_invoices=least_invoices,
        most_purchased=most_purchased,
        least_purchased=least_purchased,
        start_date=start_date_str,
        end_date=end_date_str,
        # Upgraded fields
        total_invoices=total_invoices_count,
        total_invoiced_value=total_invoiced_value,
        total_revenue_collected=total_revenue_collected,
        total_revenue_outstanding=total_revenue_outstanding,
        payment_collection_rate=payment_collection_rate,
        average_invoice_value=average_invoice_value,
        status_counts=status_counts,
        chart_months=chart_months,
        chart_invoiced=chart_invoiced,
        chart_collected=chart_collected,
        top_5_customers=top_5_customers,
        top_5_products=top_5_products,
        customers_table=customers_table,
        ai_insights=rendered_insights
    )

@app.route('/seller/invoices')
@login_required
@role_required('seller')
def seller_invoices():
    # Update overdue invoices before displaying
    update_overdue_invoices()
    
    q = request.args.get('q', '').strip()
    customer_q = request.args.get('customer', '').strip()
    status = request.args.get('status', '').strip()
    start_date_str = request.args.get('start_date', '').strip()
    end_date_str = request.args.get('end_date', '').strip()
    min_amount_str = request.args.get('min_amount', '').strip()
    max_amount_str = request.args.get('max_amount', '').strip()

    inv_query = Invoice.query.filter_by(s_id=session['user_id'], is_bill=False)
    bill_query = Invoice.query.filter_by(s_id=session['user_id'], is_bill=True)

    if q:
        q_clean = q.strip()
        q_lower = q_clean.lower()
        conditions = [
            Invoice.invoice_no.ilike(f"%{q_clean}%"),
            Invoice.notes.ilike(f"%{q_clean}%"),
            Invoice.bill_buyer_name.ilike(f"%{q_clean}%"),
            Invoice.status.ilike(f"%{q_clean}%"),
            Invoice.customer.has(
                (Customer.c_name.ilike(f"%{q_clean}%")) | 
                (Customer.c_email.ilike(f"%{q_clean}%")) | 
                (Customer.c_phone_no.ilike(f"%{q_clean}%")) | 
                (Customer.c_address.ilike(f"%{q_clean}%"))
            ),
            Invoice.items.any(InvoiceItem.product.has(
                (Product.p_name.ilike(f"%{q_clean}%")) | 
                (Product.p_description.ilike(f"%{q_clean}%"))
            )),
            db.cast(Invoice.invoice_datetime, db.String).ilike(f"%{q_clean}%"),
            db.cast(Invoice.due_date, db.String).ilike(f"%{q_clean}%")
        ]

        # Status words handling
        if q_lower in ['unpaid', 'pending']:
            conditions.append(Invoice.status == 'pending')
        elif q_lower in ['due', 'overdue']:
            conditions.append(Invoice.status.in_(['pending', 'overdue']))
        elif q_lower == 'paid':
            conditions.append(Invoice.status == 'paid')

        # Amount matching (supports commas, currency symbols like ₹, $, rs)
        clean_amount = re.sub(r'[₹$,\s]', '', q_clean)
        clean_amount = re.sub(r'^(rs\.?|inr)\s*', '', clean_amount, flags=re.IGNORECASE)
        if clean_amount and re.search(r'\d', clean_amount):
            conditions.append(db.cast(Invoice.amount, db.String).ilike(f"%{clean_amount}%"))
            conditions.append(db.cast(Invoice.tax, db.String).ilike(f"%{clean_amount}%"))
            try:
                amt_val = float(clean_amount)
                conditions.append(Invoice.amount.between(amt_val - 0.05, amt_val + 0.05))
            except ValueError:
                pass

        # Date & Month names matching
        month_map = {
            'january': '01', 'jan': '01', 'february': '02', 'feb': '02',
            'march': '03', 'mar': '03', 'april': '04', 'apr': '04',
            'may': '05', 'june': '06', 'jun': '06', 'july': '07', 'jul': '07',
            'august': '08', 'aug': '08', 'september': '09', 'sep': '09', 'sept': '09',
            'october': '10', 'oct': '10', 'november': '11', 'nov': '11', 'december': '12', 'dec': '12'
        }
        if q_lower in month_map:
            m_code = f"-{month_map[q_lower]}-"
            conditions.append(db.cast(Invoice.invoice_datetime, db.String).ilike(f"%{m_code}%"))
            conditions.append(db.cast(Invoice.due_date, db.String).ilike(f"%{m_code}%"))
        else:
            try:
                from dateutil import parser as dt_parser
                if any(sep in q_clean for sep in ['-', '/', ' ']) or any(m in q_lower for m in month_map):
                    parsed_dt = dt_parser.parse(q_clean, dayfirst=True, fuzzy=False)
                    iso_date = parsed_dt.strftime('%Y-%m-%d')
                    conditions.append(db.cast(Invoice.invoice_datetime, db.String).ilike(f"%{iso_date}%"))
                    conditions.append(db.cast(Invoice.due_date, db.String).ilike(f"%{iso_date}%"))
                    iso_month = parsed_dt.strftime('%Y-%m')
                    conditions.append(db.cast(Invoice.invoice_datetime, db.String).ilike(f"%{iso_month}%"))
                    conditions.append(db.cast(Invoice.due_date, db.String).ilike(f"%{iso_month}%"))
            except Exception:
                pass

        combined_filter = db.or_(*conditions)
        inv_query = inv_query.filter(combined_filter)
        bill_query = bill_query.filter(combined_filter)

    if customer_q:
        cust_filter = Invoice.customer.has(
            (Customer.c_name.ilike(f"%{customer_q}%")) | (Customer.c_email.ilike(f"%{customer_q}%"))
        )
        inv_query = inv_query.filter(cust_filter)
        bill_query = bill_query.filter(cust_filter)

    if status:
        inv_query = inv_query.filter(Invoice.status == status)
        bill_query = bill_query.filter(Invoice.status == status)

    # Date range filter (expects YYYY-MM-DD)
    try:
        if start_date_str:
            start_dt = datetime.strptime(start_date_str, '%Y-%m-%d')
            inv_query = inv_query.filter(Invoice.invoice_datetime >= start_dt)
            bill_query = bill_query.filter(Invoice.invoice_datetime >= start_dt)
    except ValueError:
        pass

    try:
        if end_date_str:
            end_dt = datetime.strptime(end_date_str, '%Y-%m-%d')
            end_dt_inclusive = end_dt.replace(hour=23, minute=59, second=59, microsecond=999999)
            inv_query = inv_query.filter(Invoice.invoice_datetime <= end_dt_inclusive)
            bill_query = bill_query.filter(Invoice.invoice_datetime <= end_dt_inclusive)
    except ValueError:
        pass

    # Amount range filter
    try:
        if min_amount_str:
            inv_query = inv_query.filter(Invoice.amount >= Decimal(min_amount_str))
            bill_query = bill_query.filter(Invoice.amount >= Decimal(min_amount_str))
    except Exception:
        pass
    try:
        if max_amount_str:
            inv_query = inv_query.filter(Invoice.amount <= Decimal(max_amount_str))
            bill_query = bill_query.filter(Invoice.amount <= Decimal(max_amount_str))
    except Exception:
        pass

    invoices = inv_query.order_by(Invoice.invoice_datetime.desc()).all()
    bills = bill_query.order_by(Invoice.invoice_datetime.desc()).all()
    active_tab = request.args.get('tab', 'invoices')

    return render_template(
        'seller/invoices.html',
        invoices=invoices,
        bills=bills,
        active_tab=active_tab,
        q=q,
        customer_q=customer_q,
        status=status,
        start_date=start_date_str,
        end_date=end_date_str,
        min_amount=min_amount_str,
        max_amount=max_amount_str,
        cloudconvert_available=bool(os.environ.get("CLOUDCONVERT_API_KEY"))
    )


@app.route('/seller/bills')
@login_required
@role_required('seller')
def seller_bills():
    return redirect(url_for('seller_invoices', tab='bills'))

@app.route('/seller/bills/<invoice_id>/toggle_accommodation', methods=['POST'])
@login_required
@role_required('seller')
def toggle_bill_accommodation(invoice_id):
    invoice = Invoice.query.filter_by(invoice_no=invoice_id, s_id=session['user_id'], is_bill=True).first()
    if not invoice:
        return jsonify({'success': False, 'message': 'Scanned bill not found'}), 404
        
    data = request.get_json() or {}
    accommodate = data.get('accommodate_in_metrics', True)
    
    invoice.accommodate_in_metrics = accommodate
    db.session.commit()
    
    # Log activity for this change
    desc = f"Updated accommodation state of bill {invoice_id} to {'Accommodate' if accommodate else 'Exclude'}"
    activity = Activity(
        description=desc,
        user_id=session['user_id'],
        user_role='seller',
        action_type='bill_updated'
    )
    db.session.add(activity)
    db.session.commit()
    
    return jsonify({
        'success': True,
        'accommodate_in_metrics': invoice.accommodate_in_metrics,
        'message': "Bill accommodation status updated successfully."
    })

@app.route('/seller/invoices/create', methods=['GET', 'POST'])
@login_required
@role_required('seller')
def create_invoice():
    if request.method == 'POST':
        try:
            customer_id = request.form.get('customer_id', '').strip()
            if not customer_id:
                flash('Please select a customer', 'error')
                return redirect(url_for('create_invoice'))
            
            due_date_str = request.form.get('due_date', '').strip()
            
            # Parse due date
            due_date = None
            if due_date_str:
                try:
                    due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
                except ValueError:
                    pass
            
            # Check if this is a new customer being created
            if customer_id.startswith('temp_'):
                # Create new customer
                customer_name = request.form['temp_customer_name']
                customer_email = request.form['temp_customer_email']
                customer_phone = request.form['temp_customer_phone']
                customer_address = request.form['temp_customer_address']
                
                # Check if customer email already exists
                existing_customer = Customer.query.filter_by(c_email=customer_email).first()
                if existing_customer:
                    flash('Customer with this email already exists', 'error')
                    return redirect(url_for('create_invoice'))
                
                # Generate customer ID safely
                customer_id = generate_next_customer_id()
                
                # Create new customer
                customer = Customer(
                    c_id=customer_id,
                    c_name=customer_name,
                    c_email=customer_email,
                    c_phone_no=customer_phone,
                    c_address=customer_address,
                    password='',  # Avoid DB default issues
                    s_id=session['user_id']  # Track which seller created this customer
                )
                db.session.add(customer)
                db.session.flush()  # Get the customer ID
                
                # Log activity
                log_activity('customer_created', f'Created new customer "{customer_name}" during invoice creation')
            else:
                # Get existing customer info and verify it belongs to this seller
                customer = db.session.get(Customer, customer_id)
                if not customer:
                    flash('Customer not found', 'error')
                    return redirect(url_for('create_invoice'))
                if customer.s_id != session['user_id']:
                    flash('Access denied: This customer does not belong to you', 'error')
                    return redirect(url_for('create_invoice'))
            
            # Process items
            items = []
            subtotal = Decimal('0')
            
            item_indices = sorted(list(set([
                key.split('_')[1] for key in request.form 
                if key.startswith('product_') and key.endswith('_id')
            ])))

            for item_index in item_indices:
                product_id = request.form.get(f'product_{item_index}_id')
                quantity = int(request.form.get(f'quantity_{item_index}', 1))
                discount = Decimal(request.form.get(f'discount_{item_index}', 0))

                # If a temp product was added inline, create it now
                if product_id and product_id.startswith('temp_'):
                    temp_name = request.form.get(f'temp_product_name_{item_index}')
                    temp_price = Decimal(request.form.get(f'temp_product_price_{item_index}', 0))
                    temp_stock = int(request.form.get(f'temp_product_stock_{item_index}', 0))
                    temp_desc = request.form.get(f'temp_product_desc_{item_index}', '')

                    new_product_id = generate_next_product_id()
                    product = Product(
                        p_id=new_product_id,
                        p_name=temp_name,
                        p_price=temp_price,
                        p_description=temp_desc,
                        p_stock=temp_stock,
                        s_id=session['user_id']
                    )
                    db.session.add(product)
                    db.session.flush()
                    # Log activity for product creation
                    log_activity('product_added', f'Added new product "{temp_name}" during invoice creation')
                else:
                    product = db.session.get(Product, product_id)

                if product:
                    # Ensure sufficient stock is available
                    if product.p_stock < quantity:
                        db.session.rollback()
                        flash(f'Insufficient stock for product \"{product.p_name}\". Available: {product.p_stock}', 'error')
                        return redirect(url_for('create_invoice'))
                    item_total = (product.p_price * quantity) - discount
                    subtotal += item_total
                    items.append({
                        'product': product,
                        'quantity': quantity,
                        'discount': discount,
                        'total': item_total
                    })
                else:
                    db.session.rollback()
                    flash('Selected product not found.', 'error')
                    return redirect(url_for('create_invoice'))
            
            if not items:
                flash('Please add at least one item', 'error')
                return redirect(url_for('create_invoice'))
            
            # Calculate tax as percentage of subtotal amount
            tax_rate_str = request.form.get('tax_rate')
            if tax_rate_str is not None and tax_rate_str.strip() != '':
                try:
                    tax_rate = Decimal(tax_rate_str.strip())
                    tax = ((subtotal * tax_rate) / Decimal('100')).quantize(Decimal('0.01'), rounding=decimal.ROUND_HALF_UP)
                except (ValueError, decimal.InvalidOperation):
                    tax = Decimal('0.00')
            else:
                tax_str = request.form.get('tax', '0').strip()
                try:
                    tax = Decimal(tax_str).quantize(Decimal('0.01'), rounding=decimal.ROUND_HALF_UP)
                except (ValueError, decimal.InvalidOperation):
                    tax = Decimal('0.00')

            total = subtotal + tax
            
            # Create invoice with unique ID
            # Generate unique invoice ID by checking existing ones
            existing_invoice_nos = [inv.invoice_no for inv in Invoice.query.all()]
            invoice_num = 1
            while True:
                invoice_id = f"INV-{invoice_num:03d}"
                if invoice_id not in existing_invoice_nos:
                    break
                invoice_num += 1
            
            new_invoice = Invoice(
                invoice_no=invoice_id,
                invoice_datetime=datetime.utcnow(),
                due_date=due_date,
                status='pending',
                tax=tax,
                amount=total,
                s_id=session['user_id'],
                c_id=customer_id
            )
            
            # Check if invoice is already overdue
            if due_date and due_date < date.today():
                new_invoice.status = 'overdue'
            
            db.session.add(new_invoice)
            db.session.flush()  # Get the invoice ID
            
            # Create invoice items
            for item in items:
                invoice_item = InvoiceItem(
                    invoice_no=new_invoice.invoice_no,
                    p_id=item['product'].p_id,
                    item_quantity=item['quantity'],
                    discount=item['discount']
                )
                db.session.add(invoice_item)
            
            # Adjust product stock levels immediately
            for item in items:
                product = item['product']
                if product:
                    product.p_stock = product.p_stock - item['quantity']
            
            db.session.commit()
            
            # Log activity
            log_activity('invoice_created', f'Created invoice {invoice_id} for {customer.c_name}')
            
            flash(f'Invoice {invoice_id} created successfully!', 'success')
            return redirect(url_for('view_invoice', invoice_id=invoice_id))
            
        except Exception:
            db.session.rollback()
            flash('Failed to create invoice', 'error')
    
    products = Product.query.filter_by(s_id=session['user_id'], is_synced=True).all()
    # Show only customers created by this seller and are synced
    customers = Customer.query.filter_by(s_id=session['user_id'], is_synced=True).order_by(Customer.c_name.asc()).all()
    # Convert products to dictionaries for JSON serialization
    products_data = [product.to_dict() for product in products]
    return render_template('seller/create_invoice.html', products=products_data, customers=customers)


@app.route('/seller/invoices/upload_bill', methods=['POST'])
@login_required
@role_required('seller')
def upload_bill():
    if 'bill_file' not in request.files:
        flash('No file uploaded', 'error')
        return redirect(url_for('seller_bills'))
        
    file = request.files['bill_file']
    if not file or file.filename == '':
        flash('No file selected', 'error')
        return redirect(url_for('seller_bills'))
        
    filename = file.filename.lower()
    cc_api_key = os.environ.get("CLOUDCONVERT_API_KEY")
    allowed_extensions = {'.png', '.jpg', '.jpeg', '.jfif', '.webp', '.gif', '.heic', '.heif', '.pdf'}
    image_convertible = {'.tiff'}
    doc_convertible = {'.docx', '.doc', '.xlsx', '.xls', '.txt'}
    
    if cc_api_key:
        allowed_extensions.update(image_convertible)
        allowed_extensions.update(doc_convertible)
        
    ext = os.path.splitext(filename)[1]
    if ext not in allowed_extensions:
        if cc_api_key:
            flash('Invalid file type. Allowed: PDF, PNG, JPG, JPEG, WEBP, GIF, HEIC, and convertible formats (DOCX, XLSX, TXT, TIFF).', 'error')
        else:
            flash('Invalid file type. Only PDF and standard images (PNG, JPG, JFIF, WEBP, GIF, HEIC) are allowed.', 'error')
        return redirect(url_for('seller_bills'))
        
    file_bytes = file.read()
    if not file_bytes:
        flash('Uploaded file is empty', 'error')
        return redirect(url_for('seller_bills'))
        
    # Handle CloudConvert conversion if file is a convertible type
    if ext in image_convertible or ext in doc_convertible:
        if not cc_api_key:
            flash('CloudConvert is not configured. Cannot convert this file format.', 'error')
            return redirect(url_for('seller_bills'))
            
        target_format = "png" if ext in image_convertible else "pdf"
        try:
            print(f"File {filename} needs conversion. Target format: {target_format}")
            converted_bytes, new_filename = convert_file_with_cloudconvert(file_bytes, file.filename, target_format)
            file_bytes = converted_bytes
            filename = new_filename.lower()
            ext = os.path.splitext(filename)[1]
        except Exception as e:
            print(f"Error converting file via CloudConvert: {e}")
            flash(f"Error during file conversion: {str(e)}", "error")
            return redirect(url_for('seller_bills'))
            
    # Compress and convert all natively supported image formats to JPEG immediately before OCR/storage
    if ext != '.pdf':
        print(f"Natively compressing and converting image format {ext} to JPEG...")
        file_bytes = compress_image_bytes(file_bytes)
        ext = '.jpg'
        mime_type = 'image/jpeg'
    else:
        mime_type = 'application/pdf'
        
    gemini_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not gemini_key:
        flash('Gemini API key is not configured. Please add GEMINI_API_KEY to your environment.', 'error')
        return redirect(url_for('seller_invoices'))
        
    try:
        from google import genai
        from google.genai import types
        import json
        from pydantic import BaseModel, Field
        from typing import List, Optional
        
        class BillItem(BaseModel):
            product_name: str = Field(description="Name of the item/product")
            quantity: int = Field(description="Quantity of the item")
            price: float = Field(description="Unit price of the item")
            discount: float = Field(default=0.0, description="Discount amount for this item")
            category: str = Field(description="Category of the product/item, e.g. Electronics, Groceries, Apparel, Services, Stationery, Utilities, etc.")
            tax_rate: float = Field(default=18.0, description="Recommended GST/sales tax percentage slab (e.g. 0.0, 5.0, 12.0, 18.0, 28.0) based on the product category in India.")

        class BillData(BaseModel):
            vendor_name: str = Field(description="Name of the vendor or merchant or shop")
            buyer_name: Optional[str] = Field(None, description="Name of the buyer or customer or recipient explicitly written on the bill/receipt. Leave empty/null if it's just a generic receipt or doesn't explicitly state a buyer name.")
            invoice_no: Optional[str] = Field(None, description="Invoice or bill number if present")
            billing_date: Optional[str] = Field(None, description="Billing date in YYYY-MM-DD format")
            due_date: Optional[str] = Field(None, description="Due date in YYYY-MM-DD format")
            subtotal: float = Field(description="Subtotal amount before tax and discount")
            tax: float = Field(description="Tax amount")
            total_amount: float = Field(description="Total amount including tax")
            items: List[BillItem] = Field(default=[], description="List of items on the bill")
            is_paid: bool = Field(default=False, description="True if the bill is marked as Paid, Cash, Receipt or has zero balance due")
            detected_anomalies: Optional[str] = Field(None, description="Any detected anomalies or suspicious overrides on the receipt/bill (e.g. altered dates, hand-written overrides on totals, mismatched calculations). Describe the issue if found, otherwise keep empty/null.")

        keys = get_gemini_api_keys()
        if not keys:
            flash('Gemini API key is not configured. Please configure GEMINI_API_KEY in your environment.', 'error')
            return redirect(url_for('seller_invoices'))
            
        response = None
        last_err = None
        
        # Try gemini-2.0-flash across all configured keys
        for key in keys:
            try:
                print(f"Calling Gemini 2.0 Flash to digitalize bill using key: {key[:8]}...")
                client = genai.Client(api_key=key)
                response = client.models.generate_content(
                    model='gemini-2.0-flash',
                    contents=[
                        types.Part.from_bytes(
                            data=file_bytes,
                            mime_type=mime_type
                        ),
                        "Extract all details from this receipt or bill. If any value is missing or hard to read, estimate it reasonably based on other fields."
                    ],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=BillData,
                        temperature=0.1
                    )
                )
                break
            except Exception as err:
                last_err = err
                print(f"Key {key[:8]} failed for gemini-2.0-flash: {err}")
                if "429" not in str(err) and "RESOURCE_EXHAUSTED" not in str(err):
                    continue

        # Try gemini-2.5-flash fallback on all keys if 2.0-flash failed
        if not response:
            print("gemini-2.0-flash failed across all API keys. Attempting gemini-2.5-flash fallback...")
            for key in keys:
                try:
                    print(f"Calling Gemini 2.5 Flash to digitalize bill using key: {key[:8]}...")
                    client = genai.Client(api_key=key)
                    response = client.models.generate_content(
                        model='gemini-2.5-flash',
                        contents=[
                            types.Part.from_bytes(
                                data=file_bytes,
                                mime_type=mime_type
                            ),
                            "Extract all details from this receipt or bill. If any value is missing or hard to read, estimate it reasonably based on other fields."
                        ],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=BillData,
                            temperature=0.1
                        )
                    )
                    break
                except Exception as err:
                    last_err = err
                    print(f"Key {key[:8]} failed for gemini-2.5-flash: {err}")

        # Try gemini-3.5-flash fallback on all keys if 2.5-flash failed
        if not response:
            print("gemini-2.5-flash failed across all API keys. Attempting gemini-3.5-flash fallback...")
            for key in keys:
                try:
                    print(f"Calling Gemini 3.5 Flash to digitalize bill using key: {key[:8]}...")
                    client = genai.Client(api_key=key)
                    response = client.models.generate_content(
                        model='gemini-3.5-flash',
                        contents=[
                            types.Part.from_bytes(
                                data=file_bytes,
                                mime_type=mime_type
                            ),
                            "Extract all details from this receipt or bill. If any value is missing or hard to read, estimate it reasonably based on other fields."
                        ],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=BillData,
                            temperature=0.1
                        )
                    )
                    break
                except Exception as err:
                    last_err = err
                    print(f"Key {key[:8]} failed for gemini-3.5-flash: {err}")

        # Try gemini-1.5-flash fallback on all keys if 3.5-flash failed
        if not response:
            print("gemini-3.5-flash failed across all API keys. Attempting gemini-1.5-flash fallback...")
            for key in keys:
                try:
                    print(f"Calling Gemini 1.5 Flash to digitalize bill using key: {key[:8]}...")
                    client = genai.Client(api_key=key)
                    response = client.models.generate_content(
                        model='gemini-1.5-flash',
                        contents=[
                            types.Part.from_bytes(
                                data=file_bytes,
                                mime_type=mime_type
                            ),
                            "Extract all details from this receipt or bill. If any value is missing or hard to read, estimate it reasonably based on other fields."
                        ],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=BillData,
                            temperature=0.1
                        )
                    )
                    break
                except Exception as err:
                    last_err = err
                    print(f"Key {key[:8]} failed for gemini-1.5-flash: {err}")

        # Try Groq fallback if ALL Gemini models failed
        bill_info = None
        if not response:
            print("All Gemini models failed across all API keys. Attempting Groq failover...")
            try:
                groq_response_text = digitalize_bill_with_groq(file_bytes, mime_type)
                bill_info = json.loads(groq_response_text)
                print(f"Groq OCR response: {bill_info}")
            except Exception as groq_err:
                print(f"Groq failover also failed: {groq_err}")
                if isinstance(last_err, Exception):
                    raise last_err
                else:
                    raise Exception(f"Failed to digitalize bill: Gemini failed and Groq failover also failed ({groq_err})")
        else:
            bill_info = json.loads(response.text)
            print(f"Gemini response: {bill_info}")
        
        vendor_name = bill_info.get('vendor_name', 'Unknown Vendor').strip()
        buyer_name = bill_info.get('buyer_name')
        if buyer_name:
            buyer_name = buyer_name.strip()
        subtotal = Decimal(str(bill_info.get('subtotal', 0.0)))
        tax = Decimal(str(bill_info.get('tax', 0.0)))
        total_amount = Decimal(str(bill_info.get('total_amount', 0.0)))
        extracted_invoice_no = bill_info.get('invoice_no')
        sync_db = False
        
        s_id = session['user_id']
        customer = Customer.query.filter_by(s_id=s_id, c_name=vendor_name, is_synced=sync_db).first()
        created_customer = False
        if not customer:
            customer = Customer.query.filter(
                Customer.s_id == s_id, 
                Customer.c_name.like(f"%{vendor_name}%"),
                Customer.is_synced == sync_db
            ).first()
            
        if not customer:
            c_id = generate_next_customer_id()
            customer = Customer(
                c_id=c_id,
                c_name=vendor_name,
                c_email=f"{vendor_name.lower().replace(' ', '_')}@example.com",
                c_phone_no="0000000000",
                c_address="Extracted from digitized bill",
                password='',
                s_id=s_id,
                is_synced=sync_db
            )
            db.session.add(customer)
            db.session.flush()
            created_customer = True
        else:
            c_id = customer.c_id
            
        existing_invoice_nos = {inv.invoice_no for inv in Invoice.query.all()}
        if extracted_invoice_no and extracted_invoice_no.strip() and extracted_invoice_no.strip() not in existing_invoice_nos:
            invoice_no = extracted_invoice_no.strip()
        else:
            invoice_num = 1
            while True:
                invoice_no = f"INV-{invoice_num:03d}"
                if invoice_no not in existing_invoice_nos:
                    break
                invoice_num += 1
                
        billing_date_str = bill_info.get('billing_date')
        invoice_datetime = datetime.utcnow()
        if billing_date_str:
            try:
                invoice_datetime = datetime.strptime(billing_date_str, '%Y-%m-%d')
            except ValueError:
                pass
                
        due_date_str = bill_info.get('due_date')
        due_date = None
        if due_date_str:
            try:
                due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
            except ValueError:
                pass
        if not due_date:
            due_date = (invoice_datetime + timedelta(days=30)).date()
            
        status = 'paid' if bill_info.get('is_paid') else 'pending'
        if status == 'pending' and due_date < date.today():
            status = 'overdue'
            
        # Compress and save original file (Cloudinary with local fallback)
        safe_invoice_no = "".join(c for c in invoice_no if c.isalnum() or c in ('-', '_'))
        
        original_upload_bytes = file_bytes
        if ext != '.pdf':
            original_filename = f"{safe_invoice_no}_original.jpg"
        else:
            original_filename = f"{safe_invoice_no}_original.pdf"
        
        original_path = None
        
        if cloudinary_configured:
            try:
                print("Uploading original file to Cloudinary...")
                original_upload = cloudinary.uploader.upload(
                    original_upload_bytes,
                    public_id=f"bills/{safe_invoice_no}_original",
                    resource_type="auto"
                )
                original_path = original_upload.get('secure_url')
            except Exception as cl_err:
                print(f"Cloudinary upload failed: {cl_err}. Falling back to local storage.")
                
        if not original_path:
            original_path = save_file_locally(original_upload_bytes, original_filename)

        # Double-billing duplicate check
        duplicate_bill = None
        if extracted_invoice_no:
            duplicate_bill = Invoice.query.filter_by(s_id=s_id, is_bill=True, invoice_no=extracted_invoice_no.strip()).first()
        if not duplicate_bill:
            duplicate_bill = Invoice.query.join(Customer).filter(
                Invoice.s_id == s_id,
                Invoice.is_bill == True,
                Invoice.amount == total_amount,
                Customer.c_name == vendor_name
            ).first()

        notes_parts = []
        if duplicate_bill:
            duplicate_msg = f"⚠️ Double-Billing Warning: A similar bill from '{vendor_name}' for INR {total_amount:.2f} already exists (Invoice: {duplicate_bill.invoice_no})."
            notes_parts.append(duplicate_msg)
            flash(duplicate_msg, 'warning')

        # Add anomalies check
        anomalies = bill_info.get('detected_anomalies')
        if anomalies:
            notes_parts.append(f"⚠️ Anomaly Alert: {anomalies}")

        # Add tax classification summary
        tax_summary = {}
        items_list = bill_info.get('items', [])
        for item in items_list:
            cat = item.get('category', 'General')
            tr = item.get('tax_rate', 18.0)
            tax_summary[cat] = tr
        if tax_summary:
            tax_str = " | ".join([f"{cat} (Tax: {tr}%)" for cat, tr in tax_summary.items()])
            notes_parts.append(f"Product Slabs: {tax_str}")

        bill_notes = "\n".join(notes_parts) if notes_parts else None

        new_invoice = Invoice(
            invoice_no=invoice_no,
            invoice_datetime=invoice_datetime,
            due_date=due_date,
            status=status,
            tax=tax,
            amount=total_amount,
            s_id=s_id,
            c_id=c_id,
            is_bill=True,
            original_file=original_path,
            processed_file=None,
            bill_buyer_name=buyer_name,
            notes=bill_notes
        )
        db.session.add(new_invoice)
        db.session.flush()

        
        added_products = []
        for item in items_list:
            item_name = item.get('product_name', 'Unnamed Item').strip()
            item_qty = int(item.get('quantity', 1))
            item_price = Decimal(str(item.get('price', 0.0)))
            item_discount = Decimal(str(item.get('discount', 0.0)))
            
            product = Product.query.filter_by(s_id=s_id, p_name=item_name, is_synced=sync_db).first()
            if not product:
                product = Product.query.filter(
                    Product.s_id == s_id, 
                    Product.p_name.like(f"%{item_name}%"),
                    Product.is_synced == sync_db
                ).first()
                
            if not product:
                p_id = generate_next_product_id()
                item_cat = item.get('category', 'General')
                item_tax = item.get('tax_rate', 18.0)
                product = Product(
                    p_id=p_id,
                    p_name=item_name,
                    p_price=item_price,
                    p_description=f"Category: {item_cat} | Recommended Tax: {item_tax}% | Digitized product from bill",
                    p_stock=item_qty + 10 if sync_db else 0,
                    s_id=s_id,
                    is_synced=sync_db
                )
                db.session.add(product)
                db.session.flush()
                added_products.append(item_name)
            else:
                if sync_db and product.p_stock < item_qty:
                    product.p_stock = item_qty + 10
                    
            invoice_item = InvoiceItem(
                invoice_no=invoice_no,
                p_id=product.p_id,
                item_quantity=item_qty,
                discount=item_discount
            )
            db.session.add(invoice_item)
            if sync_db:
                product.p_stock = product.p_stock - item_qty
            
        db.session.commit()
        metadata = {
            'created_customer': created_customer,
            'vendor_name': vendor_name,
            'added_products': added_products,
            'is_synced': sync_db
        }
        log_activity('bill_digitized', f'Digitized bill and created invoice {invoice_no} for vendor "{vendor_name}"|{json.dumps(metadata)}')
        
        flash(f'Successfully digitized bill! Created invoice {invoice_no} for vendor "{vendor_name}".', 'success')
        return redirect(url_for('view_invoice', invoice_id=invoice_no))
        
    except Exception as e:
        db.session.rollback()
        err_msg = str(e)
        print(f"Error digitalizing bill: {err_msg}")
        if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
            flash("AI Service is temporarily busy (Rate Limit/Quota exceeded). Please wait a few seconds and try uploading again.", "error")
        else:
            flash(f"Error digitalizing bill: {err_msg}", 'error')
        return redirect(request.referrer or url_for('seller_bills'))


@app.route('/seller/invoices/edit/<invoice_id>', methods=['GET', 'POST'])
@login_required
@role_required('seller')
def edit_invoice(invoice_id):
    invoice = Invoice.query.filter_by(invoice_no=invoice_id, s_id=session['user_id']).first()
    
    if not invoice:
        flash('Invoice not found', 'error')
        return redirect(request.referrer or url_for('seller_invoices'))
    
    # Check if invoice is cancelled - make it uneditable (except for scanned bills)
    if invoice.status == 'cancelled' and not invoice.is_bill:
        flash('Cannot edit a cancelled invoice', 'error')
        return redirect(url_for('seller_invoices'))
    
    if request.method == 'POST':
        try:
            # Update customer/vendor details if present
            customer_name = request.form.get('customer_name', '').strip()
            customer_email = request.form.get('customer_email', '').strip()
            if invoice.customer:
                if customer_name:
                    invoice.customer.c_name = customer_name
                invoice.customer.c_email = customer_email
            
            # Update invoice/bill datetime
            invoice_date_str = request.form.get('invoice_date', '').strip()
            if invoice_date_str:
                try:
                    invoice.invoice_datetime = datetime.strptime(invoice_date_str, '%Y-%m-%d')
                except ValueError:
                    pass
            
            # Update invoice status
            new_status = request.form.get('status', invoice.status)
            old_status = invoice.status
            
            # Handle cancellation - restore stock
            if new_status == 'cancelled' and old_status != 'cancelled':
                restore_stock_on_cancellation(invoice)
            
            invoice.status = new_status
            
            # Update tax
            tax_value = request.form.get('tax', '').strip()
            if tax_value:
                try:
                    invoice.tax = Decimal(tax_value)
                except (ValueError, decimal.InvalidOperation):
                    invoice.tax = Decimal('0')
            else:
                invoice.tax = Decimal('0')
            
            # Update due date
            due_date_str = request.form.get('due_date', '').strip()
            if due_date_str:
                try:
                    invoice.due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
                except ValueError:
                    pass
            
            # Check if invoice should be overdue
            if invoice.due_date and invoice.due_date < date.today() and new_status in ['pending', 'overdue']:
                invoice.status = 'overdue'
                new_status = 'overdue'
            
            # Handle item updates, additions, and deletions
            existing_item_ids = set()
            subtotal = Decimal('0')
            
            # Process existing items
            for item in invoice.items:
                item_id = item.item_id
                existing_item_ids.add(item_id)
                
                # Check if item should be deleted
                delete_key = f'delete_{item_id}'
                if delete_key in request.form:
                    product = item.product
                    if product:
                        product.p_stock = product.p_stock + item.item_quantity
                    db.session.delete(item)
                    continue
                
                # Update quantity
                quantity_key = f'quantity_{item_id}'
                if quantity_key in request.form:
                    new_quantity = int(request.form[quantity_key])
                    product = item.product
                    if product:
                        stock_diff = item.item_quantity - new_quantity
                        if stock_diff < 0 and product.p_stock < abs(stock_diff):
                            db.session.rollback()
                            flash(f'Insufficient stock for product \"{product.p_name}\" while updating invoice.', 'error')
                            return redirect(url_for('edit_invoice', invoice_id=invoice_id))
                        product.p_stock = product.p_stock + stock_diff
                    item.item_quantity = new_quantity
                
                # Update discount
                discount_key = f'discount_{item_id}'
                if discount_key in request.form:
                    discount_value = request.form[discount_key].strip()
                    try:
                        item.discount = Decimal(discount_value) if discount_value else Decimal('0')
                    except (ValueError, decimal.InvalidOperation):
                        item.discount = Decimal('0')
                
                # Update price (if product changed)
                product_key = f'product_{item_id}'
                if product_key in request.form:
                    new_product_id = request.form[product_key]
                    if new_product_id and new_product_id != item.p_id:
                        old_product = item.product
                        if old_product:
                            old_product.p_stock = old_product.p_stock + item.item_quantity
                        new_product = db.session.get(Product, new_product_id)
                        if not new_product:
                            db.session.rollback()
                            flash('Selected product not found.', 'error')
                            return redirect(url_for('edit_invoice', invoice_id=invoice_id))
                        if new_product.p_stock < item.item_quantity:
                            db.session.rollback()
                            flash(f'Insufficient stock for product \"{new_product.p_name}\".', 'error')
                            return redirect(url_for('edit_invoice', invoice_id=invoice_id))
                        new_product.p_stock = new_product.p_stock - item.item_quantity
                        item.p_id = new_product_id
                        item.product = new_product
                
                subtotal += (item.product.p_price * item.item_quantity) - item.discount
            
            # Add new items
            new_item_indices = sorted(list(set([key.split('_')[1] for key in request.form if key.startswith('new_product_') and key.endswith('_id')])))
            
            for item_index in new_item_indices:
                product_id = request.form.get(f'new_product_{item_index}_id')
                if product_id:
                    quantity = int(request.form.get(f'new_quantity_{item_index}', 1))
                    discount_value = request.form.get(f'new_discount_{item_index}', '0').strip()
                    try:
                        discount = Decimal(discount_value) if discount_value else Decimal('0')
                    except (ValueError, decimal.InvalidOperation):
                        discount = Decimal('0')
                    
                    product = db.session.get(Product, product_id)
                    if product:
                        if product.p_stock < quantity:
                            db.session.rollback()
                            flash(f'Insufficient stock for product \"{product.p_name}\".', 'error')
                            return redirect(url_for('edit_invoice', invoice_id=invoice_id))
                        new_item = InvoiceItem(
                            invoice_no=invoice.invoice_no,
                            p_id=product_id,
                            item_quantity=quantity,
                            discount=discount
                        )
                        db.session.add(new_item)
                        product.p_stock = product.p_stock - quantity
                        subtotal += (product.p_price * quantity) - discount
                    else:
                        db.session.rollback()
                        flash('Selected product not found.', 'error')
                        return redirect(url_for('edit_invoice', invoice_id=invoice_id))
            
            # Recalculate tax and total
            tax_rate_str = request.form.get('tax_rate')
            if tax_rate_str is not None and tax_rate_str.strip() != '':
                try:
                    tax_rate = Decimal(tax_rate_str.strip())
                    invoice.tax = ((subtotal * tax_rate) / Decimal('100')).quantize(Decimal('0.01'), rounding=decimal.ROUND_HALF_UP)
                except (ValueError, decimal.InvalidOperation):
                    invoice.tax = Decimal('0.00')

            invoice.amount = subtotal + invoice.tax
            
            db.session.commit()
            
            # Log activity
            log_activity('invoice_updated', f'Updated invoice {invoice_id} - Status: {new_status}')
            
            flash('Invoice updated successfully!', 'success')
            if invoice.is_bill:
                return redirect(url_for('seller_bills'))
            return redirect(url_for('seller_invoices'))
            
        except Exception as e:
            db.session.rollback()
            flash(f'Failed to update invoice: {str(e)}', 'error')
    
    products = Product.query.filter_by(s_id=session['user_id'], is_synced=True).all()
    # Show only customers created by this seller and are synced (for reference, but invoice customer is already set)
    customers = Customer.query.filter_by(s_id=session['user_id'], is_synced=True).all()
    products_data = [product.to_dict() for product in products]
    
    return render_template('seller/edit_invoice.html', invoice=invoice, products=products_data, customers=customers)


@app.route('/invoice/<invoice_id>')
@login_required
def view_invoice(invoice_id):
    invoice = db.session.get(Invoice, invoice_id)
    
    if not invoice:
        flash('Invoice not found', 'error')
        if session.get('user_role') == 'customer':
            return redirect(url_for('customer_dashboard'))
        elif session.get('user_role') == 'admin':
            return redirect(url_for('admin_dashboard'))
        return redirect(url_for('seller_dashboard'))
    
    # Check permission based on role
    role = session.get('user_role')
    if role == 'seller' and invoice.s_id != session['user_id']:
        flash('Access denied', 'error')
        return redirect(url_for('seller_dashboard'))
    elif role == 'customer' and invoice.c_id != session['user_id']:
        flash('Access denied', 'error')
        return redirect(url_for('customer_dashboard'))
    elif role not in ['seller', 'customer', 'admin']:
        flash('Access denied', 'error')
        return redirect(url_for('login'))
    
    return render_template('invoice/view.html', invoice=invoice)

def generate_invoice_pdf(invoice):
    from io import BytesIO
    import os
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import inch
    
    # 1. Logo Handling
    logo_flowable = None
    logo_path = None
    if not invoice.is_bill and invoice.seller and invoice.seller.s_logo:
        logo_path = os.path.join(app.static_folder, invoice.seller.s_logo)
        
    if logo_path and os.path.exists(logo_path):
        try:
            from PIL import Image as PILImage
            img = PILImage.open(logo_path)
            w, h = img.size
            max_w = 150.0
            scale = max_w / float(w)
            scaled_h = h * scale
            if scaled_h > 45:
                scaled_h = 45.0
                scale = scaled_h / float(h)
                scaled_w = w * scale
            else:
                scaled_w = max_w
            logo_flowable = Image(logo_path, width=scaled_w, height=scaled_h)
        except Exception as e:
            print(f"Error loading logo in PDF: {e}")
            logo_flowable = None
            
    # 2. Typography Styles
    styles = getSampleStyleSheet()
    
    title_style = ParagraphStyle(
        'DocTitle',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=24,
        leading=28,
        textColor=colors.HexColor('#000000'),
        alignment=2 # Right aligned
    )
    meta_style = ParagraphStyle(
        'DocMeta',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=9.5,
        leading=14,
        textColor=colors.HexColor('#475569'),
        alignment=2 # Right aligned
    )
    seller_title_style = ParagraphStyle(
        'SellerTitle',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=13,
        leading=17,
        textColor=colors.HexColor('#000000')
    )
    seller_body_style = ParagraphStyle(
        'SellerBody',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor('#475569')
    )
    
    # 3. Header Card Construction
    left_flowables = []
    if logo_flowable:
        left_flowables.append(logo_flowable)
        left_flowables.append(Spacer(1, 8))
    
    if invoice.is_bill:
        vendor_name = invoice.customer_name if invoice.customer_name else 'Vendor / Merchant'
        left_flowables.append(Paragraph(vendor_name, seller_title_style))
        if invoice.customer:
            if invoice.customer.c_address:
                left_flowables.append(Paragraph(invoice.customer.c_address, seller_body_style))
            if invoice.customer.c_phone_no:
                left_flowables.append(Paragraph(f"Tel: {invoice.customer.c_phone_no}", seller_body_style))
            left_flowables.append(Paragraph(f"Email: {invoice.customer_email}", seller_body_style))
    else:
        seller_name = invoice.seller.s_name if invoice.seller else 'Seller Organization'
        left_flowables.append(Paragraph(seller_name, seller_title_style))
        if invoice.seller:
            if invoice.seller.s_address:
                left_flowables.append(Paragraph(invoice.seller.s_address, seller_body_style))
            if invoice.seller.s_phone:
                left_flowables.append(Paragraph(f"Tel: {invoice.seller.s_phone}", seller_body_style))
            left_flowables.append(Paragraph(f"Email: {invoice.seller.s_email}", seller_body_style))
            
    right_flowables = []
    doc_type = "BILL" if invoice.is_bill else "INVOICE"
    right_flowables.append(Paragraph(doc_type, title_style))
    right_flowables.append(Spacer(1, 6))
    
    right_flowables.append(Paragraph(f"<b>No:</b> {invoice.id}", meta_style))
    right_flowables.append(Paragraph(f"<b>Date:</b> {invoice.date}", meta_style))
    if invoice.due_date_str:
        right_flowables.append(Paragraph(f"<b>Due Date:</b> {invoice.due_date_str}", meta_style))
        
    status_label = invoice.status.upper()
    status_color = "#10b981" if invoice.status == 'paid' else ("#ba1a1a" if invoice.status == 'overdue' else "#475569")
    right_flowables.append(Spacer(1, 4))
    right_flowables.append(Paragraph(f"<b>Status:</b> <font color='{status_color}'><b>{status_label}</b></font>", meta_style))
    
    header_table = Table([[left_flowables, right_flowables]], colWidths=[3.6 * inch, 3.4 * inch])
    header_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
    ]))
    
    header_wrapper = Table([[header_table]], colWidths=[7.5 * inch])
    header_wrapper.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#ffffff')),
        ('BOX', (0, 0), (-1, -1), 2.0, colors.HexColor('#000000')), # Thick Neo-brutalist border
        ('TOPPADDING', (0, 0), (-1, -1), 12),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 12),
        ('LEFTPADDING', (0, 0), (-1, -1), 18),
        ('RIGHTPADDING', (0, 0), (-1, -1), 18),
    ]))
    
    # 4. Bill To & Payment Card Construction
    billto_title_style = ParagraphStyle(
        'BillToTitle',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor('#64748b')
    )
    billto_name_style = ParagraphStyle(
        'BillToName',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=11.5,
        leading=15,
        textColor=colors.HexColor('#0f172a')
    )
    billto_body_style = ParagraphStyle(
        'BillToBody',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor('#475569')
    )
    
    billto_flowables = []
    if not invoice.is_bill or invoice.bill_buyer_name:
        billto_flowables.append(Paragraph("BILL TO:", billto_title_style))
        billto_flowables.append(Spacer(1, 4))
        if invoice.is_bill:
            billto_flowables.append(Paragraph(invoice.bill_buyer_name, billto_name_style))
        else:
            billto_flowables.append(Paragraph(invoice.customer_name, billto_name_style))
            if invoice.customer:
                if invoice.customer.c_address:
                    billto_flowables.append(Paragraph(invoice.customer.c_address, billto_body_style))
                if invoice.customer.c_phone_no:
                    billto_flowables.append(Paragraph(f"Tel: {invoice.customer.c_phone_no}", billto_body_style))
                billto_flowables.append(Paragraph(f"Email: {invoice.customer_email}", billto_body_style))
    else:
        billto_flowables.append(Paragraph("BILL TO:", billto_title_style))
        billto_flowables.append(Spacer(1, 4))
        billto_flowables.append(Paragraph("General Walk-in Customer", billto_name_style))
                
    payment_flowables = []
    payment_flowables.append(Paragraph("PAYMENT INFO:", billto_title_style))
    payment_flowables.append(Spacer(1, 4))
    payment_flowables.append(Paragraph("<b>Bank Name:</b> HDFC Bank Ltd", billto_body_style))
    payment_flowables.append(Paragraph("<b>Account Name:</b> Khata Billing Corp", billto_body_style))
    payment_flowables.append(Paragraph("<b>Account No:</b> 50200088991122", billto_body_style))
    payment_flowables.append(Paragraph("<b>IFSC Code:</b> HDFC0001212", billto_body_style))
    payment_flowables.append(Paragraph("<b>UPI ID:</b> payment@khata", billto_body_style))
    
    info_table = Table([[billto_flowables, payment_flowables]], colWidths=[3.75 * inch, 3.75 * inch])
    info_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
        ('BOX', (0, 0), (-1, -1), 2.0, colors.HexColor('#000000')),
        ('LEFTPADDING', (0, 0), (-1, -1), 12),
        ('RIGHTPADDING', (0, 0), (-1, -1), 12),
        ('TOPPADDING', (0, 0), (-1, -1), 10),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
        ('LINEBEFORE', (1, 0), (1, 0), 1.5, colors.HexColor('#000000')), # Thick vertical card divider
    ]))
    
    # 5. Items Table Construction
    table_header_style = ParagraphStyle(
        'TableHeader',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=9,
        leading=12,
        textColor=colors.HexColor('#ffffff')
    )
    table_cell_style = ParagraphStyle(
        'TableCell',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor('#0f172a')
    )
    table_cell_bold_style = ParagraphStyle(
        'TableCellBold',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor('#0f172a')
    )
    
    table_data = [
        [
            Paragraph("Product", table_header_style),
            Paragraph("Quantity", table_header_style),
            Paragraph("Price", table_header_style),
            Paragraph("Total", table_header_style)
        ]
    ]
    
    for item in invoice.items:
        table_data.append([
            Paragraph(item.product_name, table_cell_bold_style),
            Paragraph(str(item.item_quantity), table_cell_style),
            Paragraph(f"INR {item.price:.2f}", table_cell_style),
            Paragraph(f"INR {item.total:.2f}", table_cell_bold_style)
        ])
        
    items_table = Table(table_data, colWidths=[3.5 * inch, 1.0 * inch, 1.5 * inch, 1.5 * inch])
    items_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#4648d4')),
        ('BOX', (0, 0), (-1, -1), 2.0, colors.HexColor('#000000')), # Thick outer border
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 7),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 7),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
        ('RIGHTPADDING', (0, 0), (-1, -1), 10),
        ('LINEBELOW', (0, 0), (-1, 0), 2.0, colors.HexColor('#000000')), # Header underline
        ('LINEBELOW', (0, 1), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
        ('LINEBEFORE', (1, 0), (-1, -1), 1.0, colors.HexColor('#000000')), # Column divider grids
    ]))
    
    # 6. Notes & Summary Construction
    notes_flowables = []
    if invoice.notes:
        notes_title_style = ParagraphStyle(
            'NotesTitle',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=9.5,
            leading=13,
            textColor=colors.HexColor('#000000')
        )
        notes_body_style = ParagraphStyle(
            'NotesBody',
            parent=styles['Normal'],
            fontName='Helvetica',
            fontSize=8,
            leading=11.5,
            textColor=colors.HexColor('#475569')
        )
        notes_flowables.append(Paragraph("Notes & Remarks:", notes_title_style))
        notes_flowables.append(Spacer(1, 4))
        clean_notes = invoice.notes.replace('\n', '<br/>')
        notes_flowables.append(Paragraph(clean_notes, notes_body_style))
    else:
        notes_title_style = ParagraphStyle(
            'NotesTitle',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=9.5,
            leading=13,
            textColor=colors.HexColor('#94a3b8')
        )
        notes_flowables.append(Paragraph("No additional notes or remarks.", notes_title_style))
        
    summary_label_style = ParagraphStyle(
        'SummaryLabel',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8.5,
        leading=13,
        textColor=colors.HexColor('#475569'),
        alignment=2
    )
    summary_val_style = ParagraphStyle(
        'SummaryVal',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8.5,
        leading=13,
        textColor=colors.HexColor('#0f172a'),
        alignment=2
    )
    total_label_style = ParagraphStyle(
        'TotalLabel',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=10,
        leading=15,
        textColor=colors.HexColor('#000000'),
        alignment=2
    )
    total_val_style = ParagraphStyle(
        'TotalVal',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=11.5,
        leading=15,
        textColor=colors.HexColor('#4648d4'),
        alignment=2
    )
    
    subtotal = invoice.amount - invoice.tax
    summary_data = [
        [
            Paragraph("Subtotal:", summary_label_style),
            Paragraph(f"INR {subtotal:.2f}", summary_val_style)
        ],
        [
            Paragraph("Tax:", summary_label_style),
            Paragraph(f"INR {invoice.tax:.2f}", summary_val_style)
        ],
        [
            Paragraph("Total Amount:", total_label_style),
            Paragraph(f"INR {invoice.amount:.2f}", total_val_style)
        ]
    ]
    
    summary_table = Table(summary_data, colWidths=[1.65 * inch, 1.65 * inch])
    summary_table.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'RIGHT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('LINEBELOW', (0, 0), (-1, 0), 0.5, colors.HexColor('#cbd5e1')),
        ('LINEBELOW', (0, 1), (-1, 1), 1.5, colors.HexColor('#000000')),
        ('BACKGROUND', (0, 2), (-1, 2), colors.HexColor('#fef08a')), # Neo-brutalist total highlight
        ('BOX', (0, 2), (-1, 2), 1.5, colors.HexColor('#000000')),
        ('LEFTPADDING', (0, 2), (-1, 2), 6),
        ('RIGHTPADDING', (0, 2), (-1, 2), 6),
        ('TOPPADDING', (0, 2), (-1, 2), 5),
        ('BOTTOMPADDING', (0, 2), (-1, 2), 5),
    ]))
    
    bottom_table = Table([[notes_flowables, summary_table]], colWidths=[3.75 * inch, 3.75 * inch])
    bottom_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#ffffff')),
        ('BOX', (0, 0), (-1, -1), 2.0, colors.HexColor('#000000')),
        ('LEFTPADDING', (0, 0), (-1, -1), 12),
        ('RIGHTPADDING', (0, 0), (-1, -1), 12),
        ('TOPPADDING', (0, 0), (-1, -1), 10),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
        ('LINEBEFORE', (1, 0), (1, 0), 1.5, colors.HexColor('#000000')),
    ]))
    
    # 7. Document Assembly
    story = []
    story.append(header_wrapper)
    story.append(Spacer(1, 18))
    story.append(info_table)
    story.append(Spacer(1, 18))
    story.append(items_table)
    story.append(Spacer(1, 18))
    story.append(bottom_table)
    
    # 7.5 Terms & Conditions
    terms_title_style = ParagraphStyle(
        'TermsTitle',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=7.5,
        leading=10,
        textColor=colors.HexColor('#475569')
    )
    terms_body_style = ParagraphStyle(
        'TermsBody',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=6.5,
        leading=9,
        textColor=colors.HexColor('#64748b')
    )
    story.append(Spacer(1, 12))
    story.append(Paragraph("TERMS & CONDITIONS", terms_title_style))
    story.append(Spacer(1, 2))
    story.append(Paragraph("1. All sales are final. Interest at the rate of 18% p.a. will be charged if payment is not made within the due date.<br/>2. Goods once sold will not be taken back or exchanged. Any disputes shall be subject to local municipal jurisdiction.", terms_body_style))
    
    # 8. Canvas Background & Footer Setup
    def draw_page(canvas, doc):
        canvas.saveState()
        # Thick outer black border
        canvas.setStrokeColor(colors.HexColor('#000000'))
        canvas.setLineWidth(2.5)
        canvas.rect(20, 20, 612 - 40, 792 - 40)
        
        # Thin inner accent border
        canvas.setLineWidth(0.75)
        canvas.rect(24, 24, 612 - 48, 792 - 48)
        
        # Divider line
        canvas.setStrokeColor(colors.HexColor('#e2e8f0'))
        canvas.setLineWidth(0.5)
        canvas.line(36, 50, 612 - 36, 50)
        
        # Footer text
        canvas.setFont('Helvetica-Bold', 8)
        canvas.setFillColor(colors.HexColor('#475569'))
        canvas.drawCentredString(612 / 2.0, 35, "Generated by KHATA Invoice Management System. Thank you for your business!")
        canvas.restoreState()
        
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=60 # Extended margins to prevent footer overlapping
    )
    
    doc.build(story, onFirstPage=draw_page, onLaterPages=draw_page)
    buffer.seek(0)
    return buffer

@app.route('/invoice/<invoice_id>/pdf')
@login_required
def download_invoice_pdf(invoice_id):
    invoice = db.session.get(Invoice, invoice_id)
    if not invoice:
        flash('Invoice not found', 'error')
        if session.get('user_role') == 'customer':
            return redirect(url_for('customer_dashboard'))
        elif session.get('user_role') == 'admin':
            return redirect(url_for('admin_dashboard'))
        return redirect(url_for('seller_dashboard'))
        
    role = session.get('user_role')
    if role == 'seller' and invoice.s_id != session['user_id']:
        flash('Access denied', 'error')
        return redirect(url_for('seller_dashboard'))
    elif role == 'customer' and invoice.c_id != session['user_id']:
        flash('Access denied', 'error')
        return redirect(url_for('customer_dashboard'))
    elif role not in ['seller', 'customer', 'admin']:
        flash('Access denied', 'error')
        return redirect(url_for('login'))
        
    try:
        from flask import send_file
        buffer = generate_invoice_pdf(invoice)
        filename = f"Invoice_{invoice.id}.pdf" if not invoice.is_bill else f"Bill_{invoice.id}.pdf"
        return send_file(
            buffer,
            as_attachment=True,
            download_name=filename,
            mimetype='application/pdf'
        )
    except Exception as e:
        import traceback
        traceback.print_exc()
        flash(f'Failed to generate PDF: {str(e)}', 'error')
        return redirect(url_for('view_invoice', invoice_id=invoice_id))

@app.route('/invoice/<invoice_id>/csv')
@login_required
def download_invoice_csv(invoice_id):
    invoice = db.session.get(Invoice, invoice_id)
    if not invoice:
        flash('Invoice not found', 'error')
        if session.get('user_role') == 'customer':
            return redirect(url_for('customer_dashboard'))
        elif session.get('user_role') == 'admin':
            return redirect(url_for('admin_dashboard'))
        return redirect(url_for('seller_dashboard'))
        
    role = session.get('user_role')
    if role == 'seller' and invoice.s_id != session['user_id']:
        flash('Access denied', 'error')
        return redirect(url_for('seller_dashboard'))
    elif role == 'customer' and invoice.c_id != session['user_id']:
        flash('Access denied', 'error')
        return redirect(url_for('customer_dashboard'))
    elif role not in ['seller', 'customer', 'admin']:
        flash('Access denied', 'error')
        return redirect(url_for('login'))
        
    try:
        import csv
        from io import StringIO
        from flask import Response
        
        si = StringIO()
        cw = csv.writer(si)
        
        cw.writerow(["DOCUMENT TYPE", "BILL" if invoice.is_bill else "INVOICE"])
        cw.writerow(["Document Number", invoice.id])
        cw.writerow(["Date", invoice.date])
        cw.writerow(["Due Date", invoice.due_date_str or "N/A"])
        cw.writerow(["Status", invoice.status.upper()])
        cw.writerow([])
        
        cw.writerow(["SELLER DETAILS"])
        if invoice.seller:
            cw.writerow(["Name", invoice.seller.s_name])
            cw.writerow(["Address", invoice.seller.s_address or ""])
            cw.writerow(["Phone", invoice.seller.s_phone or ""])
            cw.writerow(["Email", invoice.seller.s_email])
        cw.writerow([])
        
        cw.writerow(["BILL TO"])
        if invoice.is_bill:
            cw.writerow(["Name", invoice.bill_buyer_name or ""])
        else:
            cw.writerow(["Name", invoice.customer_name])
            if invoice.customer:
                cw.writerow(["Address", invoice.customer.c_address or ""])
                cw.writerow(["Phone", invoice.customer.c_phone_no or ""])
                cw.writerow(["Email", invoice.customer_email])
        cw.writerow([])
        
        cw.writerow(["LINE ITEMS"])
        cw.writerow(["Product Name", "Quantity", "Price", "Discount", "Total"])
        for item in invoice.items:
            cw.writerow([
                item.product_name,
                item.item_quantity,
                f"{item.price:.2f}",
                f"{item.discount:.2f}",
                f"{item.total:.2f}"
            ])
        cw.writerow([])
        
        subtotal = invoice.amount - invoice.tax
        cw.writerow(["SUMMARY"])
        cw.writerow(["Subtotal", f"{subtotal:.2f}"])
        cw.writerow(["Tax", f"{invoice.tax:.2f}"])
        cw.writerow(["Total Amount", f"{invoice.amount:.2f}"])
        cw.writerow([])
        
        if invoice.notes:
            cw.writerow(["NOTES & REMARKS"])
            cw.writerow([invoice.notes])
            
        output = si.getvalue()
        filename = f"Invoice_{invoice.id}.csv" if not invoice.is_bill else f"Bill_{invoice.id}.csv"
        
        return Response(
            output,
            mimetype="text/csv",
            headers={"Content-disposition": f"attachment; filename={filename}"}
        )
    except Exception as e:
        flash(f'Failed to generate CSV: {str(e)}', 'error')
        return redirect(url_for('view_invoice', invoice_id=invoice_id))

@app.route('/invoice/<invoice_id>/xlsx')
@login_required
def download_invoice_xlsx(invoice_id):
    invoice = db.session.get(Invoice, invoice_id)
    if not invoice:
        flash('Invoice not found', 'error')
        if session.get('user_role') == 'customer':
            return redirect(url_for('customer_dashboard'))
        elif session.get('user_role') == 'admin':
            return redirect(url_for('admin_dashboard'))
        return redirect(url_for('seller_dashboard'))
        
    role = session.get('user_role')
    if role == 'seller' and invoice.s_id != session['user_id']:
        flash('Access denied', 'error')
        return redirect(url_for('seller_dashboard'))
    elif role == 'customer' and invoice.c_id != session['user_id']:
        flash('Access denied', 'error')
        return redirect(url_for('customer_dashboard'))
    elif role not in ['seller', 'customer', 'admin']:
        flash('Access denied', 'error')
        return redirect(url_for('login'))
        
    try:
        import openpyxl
        from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
        from io import BytesIO
        from flask import send_file
        
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Document Detail"
        ws.views.sheetView[0].showGridLines = True
        
        indigo_fill = PatternFill(start_color="4648D4", end_color="4648D4", fill_type="solid")
        grey_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
        yellow_fill = PatternFill(start_color="FEF08A", end_color="FEF08A", fill_type="solid")
        
        font_title = Font(name="Arial", size=16, bold=True, color="FFFFFF")
        font_header = Font(name="Arial", size=11, bold=True, color="FFFFFF")
        font_bold = Font(name="Arial", size=10, bold=True, color="000000")
        font_regular = Font(name="Arial", size=10, color="333333")
        font_section = Font(name="Arial", size=11, bold=True, color="000000")
        
        thin_border = Border(
            left=Side(style='thin', color='CCCCCC'),
            right=Side(style='thin', color='CCCCCC'),
            top=Side(style='thin', color='CCCCCC'),
            bottom=Side(style='thin', color='CCCCCC')
        )
        box_border = Border(
            left=Side(style='medium', color='000000'),
            right=Side(style='medium', color='000000'),
            top=Side(style='medium', color='000000'),
            bottom=Side(style='medium', color='000000')
        )
        
        ws.merge_cells("A1:E2")
        title_cell = ws["A1"]
        title_cell.value = f"  {'BILL' if invoice.is_bill else 'INVOICE'} - {invoice.id}"
        title_cell.font = font_title
        title_cell.fill = indigo_fill
        title_cell.alignment = Alignment(vertical="center")
        
        ws["A4"] = "Date:"
        ws["A4"].font = font_bold
        ws["B4"] = invoice.date
        ws["B4"].font = font_regular
        
        ws["D4"] = "Status:"
        ws["D4"].font = font_bold
        ws["E4"] = invoice.status.upper()
        ws["E4"].font = font_bold
        
        if invoice.due_date_str:
            ws["A5"] = "Due Date:"
            ws["A5"].font = font_bold
            ws["B5"] = invoice.due_date_str
            ws["B5"].font = font_regular
            
        ws["A7"] = "FROM (SELLER):"
        ws["A7"].font = font_section
        ws["D7"] = "TO (BILL TO):"
        ws["D7"].font = font_section
        
        if invoice.seller:
            ws["A8"] = invoice.seller.s_name
            ws["A8"].font = font_bold
            ws["A9"] = invoice.seller.s_address or ""
            ws["A9"].font = font_regular
            ws["A10"] = f"Phone: {invoice.seller.s_phone or ''}"
            ws["A10"].font = font_regular
            ws["A11"] = f"Email: {invoice.seller.s_email}"
            ws["A11"].font = font_regular
            
        if invoice.is_bill:
            ws["D8"] = invoice.bill_buyer_name or ""
            ws["D8"].font = font_bold
        else:
            ws["D8"] = invoice.customer_name
            ws["D8"].font = font_bold
            if invoice.customer:
                ws["D9"] = invoice.customer.c_address or ""
                ws["D9"].font = font_regular
                ws["D10"] = f"Phone: {invoice.customer.c_phone_no or ''}"
                ws["D10"].font = font_regular
                ws["D11"] = f"Email: {invoice.customer_email}"
                ws["D11"].font = font_regular
                
        start_row = 13
        ws.cell(row=start_row, column=1, value="Product Name").font = font_header
        ws.cell(row=start_row, column=1).fill = indigo_fill
        ws.cell(row=start_row, column=2, value="Quantity").font = font_header
        ws.cell(row=start_row, column=2).fill = indigo_fill
        ws.cell(row=start_row, column=2).alignment = Alignment(horizontal="right")
        ws.cell(row=start_row, column=3, value="Price").font = font_header
        ws.cell(row=start_row, column=3).fill = indigo_fill
        ws.cell(row=start_row, column=3).alignment = Alignment(horizontal="right")
        ws.cell(row=start_row, column=4, value="Discount").font = font_header
        ws.cell(row=start_row, column=4).fill = indigo_fill
        ws.cell(row=start_row, column=4).alignment = Alignment(horizontal="right")
        ws.cell(row=start_row, column=5, value="Total").font = font_header
        ws.cell(row=start_row, column=5).fill = indigo_fill
        ws.cell(row=start_row, column=5).alignment = Alignment(horizontal="right")
        
        current_row = start_row
        for item in invoice.items:
            current_row += 1
            ws.cell(row=current_row, column=1, value=item.product_name).font = font_bold
            ws.cell(row=current_row, column=1).border = thin_border
            ws.cell(row=current_row, column=2, value=item.item_quantity).font = font_regular
            ws.cell(row=current_row, column=2).border = thin_border
            ws.cell(row=current_row, column=2).alignment = Alignment(horizontal="right")
            ws.cell(row=current_row, column=3, value=float(item.price)).font = font_regular
            ws.cell(row=current_row, column=3).border = thin_border
            ws.cell(row=current_row, column=3).number_format = '₹#,##0.00'
            ws.cell(row=current_row, column=3).alignment = Alignment(horizontal="right")
            ws.cell(row=current_row, column=4, value=float(item.discount)).font = font_regular
            ws.cell(row=current_row, column=4).border = thin_border
            ws.cell(row=current_row, column=4).number_format = '₹#,##0.00'
            ws.cell(row=current_row, column=4).alignment = Alignment(horizontal="right")
            ws.cell(row=current_row, column=5, value=float(item.total)).font = font_bold
            ws.cell(row=current_row, column=5).border = thin_border
            ws.cell(row=current_row, column=5).number_format = '₹#,##0.00'
            ws.cell(row=current_row, column=5).alignment = Alignment(horizontal="right")
            
        current_row += 2
        subtotal = float(invoice.amount - invoice.tax)
        
        ws.cell(row=current_row, column=4, value="Subtotal:").font = font_regular
        ws.cell(row=current_row, column=4).alignment = Alignment(horizontal="right")
        ws.cell(row=current_row, column=5, value=subtotal).font = font_regular
        ws.cell(row=current_row, column=5).number_format = '₹#,##0.00'
        ws.cell(row=current_row, column=5).alignment = Alignment(horizontal="right")
        
        current_row += 1
        ws.cell(row=current_row, column=4, value="Tax:").font = font_regular
        ws.cell(row=current_row, column=4).alignment = Alignment(horizontal="right")
        ws.cell(row=current_row, column=5, value=float(invoice.tax)).font = font_regular
        ws.cell(row=current_row, column=5).number_format = '₹#,##0.00'
        ws.cell(row=current_row, column=5).alignment = Alignment(horizontal="right")
        
        current_row += 1
        ws.cell(row=current_row, column=4, value="Total Amount:").font = font_bold
        ws.cell(row=current_row, column=4).fill = yellow_fill
        ws.cell(row=current_row, column=4).alignment = Alignment(horizontal="right")
        ws.cell(row=current_row, column=4).border = box_border
        
        ws.cell(row=current_row, column=5, value=float(invoice.amount)).font = Font(name="Arial", size=10, bold=True, color="4648D4")
        ws.cell(row=current_row, column=5).fill = yellow_fill
        ws.cell(row=current_row, column=5).number_format = '₹#,##0.00'
        ws.cell(row=current_row, column=5).alignment = Alignment(horizontal="right")
        ws.cell(row=current_row, column=5).border = box_border
        
        if invoice.notes:
            current_row += 2
            ws.cell(row=current_row, column=1, value="Notes & Remarks:").font = font_bold
            current_row += 1
            ws.merge_cells(start_row=current_row, start_column=1, end_row=current_row+2, end_column=5)
            notes_cell = ws.cell(row=current_row, column=1)
            notes_cell.value = invoice.notes
            notes_cell.font = font_regular
            notes_cell.alignment = Alignment(vertical="top", wrap_text=True)
            notes_cell.fill = grey_fill
            
            for r in range(current_row, current_row + 3):
                for c in range(1, 6):
                    ws.cell(row=r, column=c).border = thin_border
            
        from openpyxl.utils import get_column_letter
        for col in ws.columns:
            max_len = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                val_str = str(cell.value or '')
                if len(val_str) > max_len:
                    max_len = len(val_str)
            ws.column_dimensions[col_letter].width = max(max_len + 3, 12)
            
        ws.column_dimensions['A'].width = 30
        
        buffer = BytesIO()
        wb.save(buffer)
        buffer.seek(0)
        
        filename = f"Invoice_{invoice.id}.xlsx" if not invoice.is_bill else f"Bill_{invoice.id}.xlsx"
        return send_file(
            buffer,
            as_attachment=True,
            download_name=filename,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
    except Exception as e:
        import traceback
        traceback.print_exc()
        flash(f'Failed to generate Excel: {str(e)}', 'error')
        return redirect(url_for('view_invoice', invoice_id=invoice_id))

@app.route('/invoice/<invoice_id>/json')
@login_required
def download_invoice_json(invoice_id):
    invoice = db.session.get(Invoice, invoice_id)
    if not invoice:
        flash('Invoice not found', 'error')
        if session.get('user_role') == 'customer':
            return redirect(url_for('customer_dashboard'))
        elif session.get('user_role') == 'admin':
            return redirect(url_for('admin_dashboard'))
        return redirect(url_for('seller_dashboard'))
        
    role = session.get('user_role')
    if role == 'seller' and invoice.s_id != session['user_id']:
        flash('Access denied', 'error')
        return redirect(url_for('seller_dashboard'))
    elif role == 'customer' and invoice.c_id != session['user_id']:
        flash('Access denied', 'error')
        return redirect(url_for('customer_dashboard'))
    elif role not in ['seller', 'customer', 'admin']:
        flash('Access denied', 'error')
        return redirect(url_for('login'))
        
    try:
        from flask import jsonify
        data = invoice.to_dict()
        filename = f"Invoice_{invoice.id}.json" if not invoice.is_bill else f"Bill_{invoice.id}.json"
        
        response = jsonify(data)
        response.headers.set('Content-Disposition', 'attachment', filename=filename)
        return response
    except Exception as e:
        flash(f'Failed to generate JSON: {str(e)}', 'error')
        return redirect(url_for('view_invoice', invoice_id=invoice_id))

@app.route('/seller/invoices/delete/<invoice_id>')
@login_required
@role_required('seller')
def delete_invoice(invoice_id):
    is_bill = False
    try:
        # Verify invoice belongs to this seller
        invoice = Invoice.query.filter_by(invoice_no=invoice_id, s_id=session['user_id']).first()
        if not invoice:
            flash('Invoice not found or access denied', 'error')
            return redirect(url_for('seller_invoices'))
        
        is_bill = invoice.is_bill
        
        # Log activity before deletion
        log_activity('invoice_deleted', f'Deleted invoice {invoice_id} for {invoice.customer.c_name if invoice.customer else "Unknown Customer"}')
        
        # If the invoice was not already cancelled, restore product stock
        if invoice.status != 'cancelled':
            for item in invoice.items:
                product = item.product
                if product:
                    product.p_stock = product.p_stock + item.item_quantity
        
        # Delete invoice (invoice_items will be cascade deleted due to relationship/DB constraints)
        original_file = invoice.original_file
        processed_file = invoice.processed_file
        
        db.session.delete(invoice)
        db.session.commit()
        
        # Clean up files from storage to save space
        if original_file:
            delete_file_from_storage(original_file)
        if processed_file:
            delete_file_from_storage(processed_file)
            
        if is_bill:
            flash('Bill deleted successfully!', 'success')
        else:
            flash('Invoice deleted successfully!', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Failed to delete invoice: {str(e)}', 'error')
        
    if is_bill:
        return redirect(url_for('seller_bills'))
    return redirect(url_for('seller_invoices'))

@app.route('/seller/invoices/bulk_delete', methods=['POST'])
@login_required
@role_required('seller')
def bulk_delete_invoices():
    is_bill = request.form.get('is_bill') == 'true' or request.args.get('tab') == 'bills'
    try:
        invoice_ids = request.form.getlist('invoice_ids')
        if not invoice_ids:
            flash('No items selected for deletion.', 'warning')
            return redirect(url_for('seller_bills' if is_bill else 'seller_invoices'))
        
        deleted_count = 0
        for inv_id in invoice_ids:
            invoice = Invoice.query.filter_by(invoice_no=inv_id, s_id=session['user_id']).first()
            if not invoice:
                continue
            
            is_bill = is_bill or invoice.is_bill
            
            # Log activity before deletion
            log_activity('invoice_deleted', f'Deleted {"bill" if invoice.is_bill else "invoice"} {inv_id} for {invoice.customer.c_name if invoice.customer else "Unknown Customer"}')
            
            # Restore product stock if not cancelled and not a bill
            if invoice.status != 'cancelled' and not invoice.is_bill:
                for item in invoice.items:
                    product = item.product
                    if product:
                        product.p_stock = product.p_stock + item.item_quantity
            
            original_file = invoice.original_file
            processed_file = invoice.processed_file
            
            db.session.delete(invoice)
            deleted_count += 1
            
            if original_file:
                delete_file_from_storage(original_file)
            if processed_file:
                delete_file_from_storage(processed_file)
                
        db.session.commit()
        
        if deleted_count > 0:
            item_type = "bill(s)" if is_bill else "invoice(s)"
            flash(f'Successfully deleted {deleted_count} {item_type}!', 'success')
        else:
            flash('No matching items found to delete.', 'error')
            
    except Exception as e:
        db.session.rollback()
        flash(f'Failed to delete items: {str(e)}', 'error')
        
    if is_bill:
        return redirect(url_for('seller_bills'))
    return redirect(url_for('seller_invoices'))

@app.route('/seller/invoices/update_notes/<invoice_id>', methods=['POST'])
@login_required
@role_required('seller')
def update_invoice_notes(invoice_id):
    try:
        # Verify invoice belongs to this seller
        invoice = Invoice.query.filter_by(invoice_no=invoice_id, s_id=session['user_id']).first()
        if not invoice:
            return jsonify({'success': False, 'message': 'Invoice not found or access denied'}), 404
        
        data = request.get_json()
        notes = data.get('notes', '').strip()
        
        invoice.notes = notes
        db.session.commit()
        
        # Log activity
        log_activity('invoice_notes_updated', f'Updated notes for invoice {invoice_id}')
        
        return jsonify({'success': True, 'message': 'Notes updated successfully!'})
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'message': f'Failed to update notes: {str(e)}'}), 500


def find_invoice_by_no(inv_no, s_id, user_text=None):
    """Finds an invoice for the given seller by invoice number, prioritizing unpaid/pending ones and resolving LLM ambiguities."""
    if not inv_no:
        return None
        
    # Gather potential search terms
    search_terms = []
    if inv_no:
        search_terms.append(inv_no)
    
    # If raw user text is provided, extract numeric parts (e.g. "002" from "update invoice 002 to paid")
    if user_text:
        import re
        # Find all numbers in the user text, prioritizing longer ones (e.g. 002 over 2)
        numbers = re.findall(r'\d+', user_text)
        for num in sorted(numbers, key=len, reverse=True):
            if num not in search_terms:
                search_terms.append(num)
                
    all_invoices = Invoice.query.filter_by(s_id=s_id).all()
    
    # We will try to match using the search terms in order of specificity
    for term in search_terms:
        clean_req = "".join(c for c in str(term) if c.isalnum()).lower()
        if not clean_req:
            continue
            
        unpaid_matches = []
        paid_matches = []
        
        # 1. Exact clean match
        for inv in all_invoices:
            clean_db = "".join(c for c in inv.invoice_no if c.isalnum()).lower()
            if clean_db == clean_req:
                if inv.status.lower() != 'paid':
                    unpaid_matches.append(inv)
                else:
                    paid_matches.append(inv)
                    
        if unpaid_matches:
            return unpaid_matches[0]
        if paid_matches and len(search_terms) == 1:
            # Only return exact paid match if we don't have other search terms to check
            return paid_matches[0]
            
        # 2. Suffix or partial match
        for inv in all_invoices:
            clean_db = "".join(c for c in inv.invoice_no if c.isalnum()).lower()
            if clean_db.endswith(clean_req) or clean_req in clean_db:
                if inv.status.lower() != 'paid':
                    unpaid_matches.append(inv)
                else:
                    paid_matches.append(inv)
                    
        if unpaid_matches:
            return unpaid_matches[0]
            
    # Fallback to the first exact match if nothing else worked
    if inv_no:
        invoice = Invoice.query.filter_by(invoice_no=inv_no, s_id=s_id).first()
        if invoice:
            return invoice
            
    return None


@app.route('/api/ai/history', methods=['GET'])
@login_required
def get_chat_history():
    try:
        if 'user_id' not in session or session.get('user_role') != 'seller':
            return jsonify({'error': 'Unauthorized', 'success': False}), 403
            
        messages = ChatMessage.query.filter_by(s_id=session['user_id']).order_by(ChatMessage.timestamp.asc()).all()
        return jsonify({
            'success': True,
            'history': [msg.to_dict() for msg in messages]
        })
    except Exception as e:
        return jsonify({'error': str(e), 'success': False}), 500

@app.route('/api/ai/process', methods=['POST'])
@login_required
def process_ai_command():
    try:
        # Validate session first
        if 'user_id' not in session or 'user_role' not in session:
            return jsonify({'error': 'Session expired. Please log in again.', 'success': False}), 401
        
        if session.get('user_role') != 'seller':
            return jsonify({'error': 'Access denied. This feature is only available for sellers.', 'success': False}), 403
        
        data = request.json
        if not data:
            return jsonify({'error': 'Invalid request data', 'success': False}), 400
        
        user_text = data.get('text', '').strip()
        language = data.get('language', 'en-IN')
        
        if not user_text:
            return jsonify({'error': 'No text provided', 'success': False}), 400

        # Save user message to persistent DB
        db.session.add(ChatMessage(s_id=session['user_id'], role='user', content=user_text))
        db.session.commit()

        # Fetch last 15 messages from DB for context
        past_messages = ChatMessage.query.filter_by(s_id=session['user_id'])\
                                           .filter(ChatMessage.content != user_text)\
                                           .order_by(ChatMessage.timestamp.desc())\
                                           .limit(15).all()
        past_messages.reverse()
        history = [{'role': msg.role, 'content': msg.content} for msg in past_messages]
        
        # Get context (products and customers) - only for current seller and are synced
        products = Product.query.filter_by(s_id=session['user_id'], is_synced=True).all()
        customers = Customer.query.filter_by(s_id=session['user_id'], is_synced=True).all()
        
        # Aggregate Business Stats
        stats = {
            'revenue': 0.0,
            'revenue_collected': 0.0,
            'revenue_due': 0.0,
            'invoices_count': 0,
            'customers_count': 0,
            'products_count': len(products),
            'low_stock': [],
            'top_selling': [],
            'recent_invoices': []
        }
        try:
            revenue_val = db.session.query(db.func.sum(Invoice.amount)).filter(Invoice.s_id == session['user_id'], Invoice.is_bill == False).scalar() or 0.0
            stats['revenue'] = float(revenue_val)
            
            revenue_collected_val = db.session.query(db.func.sum(Invoice.amount)).filter(
                Invoice.s_id == session['user_id'], 
                Invoice.is_bill == False,
                Invoice.status == 'paid'
            ).scalar() or 0.0
            stats['revenue_collected'] = float(revenue_collected_val)
            
            revenue_due_val = db.session.query(db.func.sum(Invoice.amount)).filter(
                Invoice.s_id == session['user_id'], 
                Invoice.is_bill == False,
                Invoice.status.in_(['pending', 'overdue'])
            ).scalar() or 0.0
            stats['revenue_due'] = float(revenue_due_val)
            
            stats['invoices_count'] = Invoice.query.filter_by(s_id=session['user_id'], is_bill=False).count()
            stats['customers_count'] = Customer.query.filter_by(s_id=session['user_id'], is_synced=True).count()
            
            low_stock_products = Product.query.filter(Product.s_id == session['user_id'], Product.is_synced == True, Product.p_stock < 10).all()
            stats['low_stock'] = [{'name': p.p_name, 'stock': p.p_stock} for p in low_stock_products]
            
            top_selling = db.session.query(
                Product.p_name,
                db.func.sum(InvoiceItem.item_quantity).label('qty')
            ).join(
                InvoiceItem, Product.p_id == InvoiceItem.p_id
            ).join(
                Invoice, InvoiceItem.invoice_no == Invoice.invoice_no
            ).filter(
                Invoice.s_id == session['user_id'],
                Product.is_synced == True,
                Invoice.is_bill == False
            ).group_by(
                Product.p_name
            ).order_by(
                db.text('qty DESC')
            ).limit(3).all()
            stats['top_selling'] = [{'name': name, 'quantity': int(qty)} for name, qty in top_selling]
            
            recent_invoices = Invoice.query.filter_by(s_id=session['user_id'], is_bill=False).order_by(Invoice.invoice_datetime.desc()).limit(3).all()
            stats['recent_invoices'] = [{
                'invoice_no': inv.invoice_no,
                'customer_name': inv.customer.c_name if inv.customer else 'Unknown',
                'amount': float(inv.amount),
                'status': inv.status
            } for inv in recent_invoices]
        except Exception as e:
            print(f"Error compiling business stats context: {e}")
            
        # Get all invoices for this seller to allow AI to query the database
        invoices = Invoice.query.filter_by(s_id=session['user_id']).all()
        invoices_data = []
        for inv in invoices:
            invoices_data.append({
                'invoice_no': inv.invoice_no,
                'customer_name': inv.customer.c_name if inv.customer else 'Unknown',
                'amount': float(inv.amount),
                'status': inv.status,
                'date': inv.invoice_datetime.strftime('%Y-%m-%d') if inv.invoice_datetime else 'N/A',
                'due_date': inv.due_date.strftime('%Y-%m-%d') if inv.due_date else 'N/A',
                'is_bill': inv.is_bill,
                'accommodate_in_metrics': inv.accommodate_in_metrics,
                'items': [{'name': item.product.p_name if item.product else 'Unknown', 'quantity': item.item_quantity} for item in inv.items]
            })

        context = {
            'products': [p.to_dict() for p in products],
            'customers': [c.to_dict() for c in customers],
            'invoices': invoices_data,
            'stats': stats
        }
        
        result = ai_service.parse_command(user_text, context, history, language=language)
        
        # Normalize intent if LLM returns specific database operation name directly as the intent
        intent = result.get('intent')
        db_operations = [
            'update_invoice_status', 'update_invoice_due_date', 'delete_invoice', 
            'delete_product', 'delete_customer', 'update_product_price', 
            'update_product_stock', 'update_customer_details'
        ]
        if intent in db_operations:
            result['intent'] = 'db_operation'
            if 'data' not in result or not result['data']:
                result['data'] = {}
            if 'operation' not in result['data']:
                result['data']['operation'] = intent
        
        # Inject live statistics context if the user requested business insights
        if result.get('intent') == 'business_insights':
            result['data'] = stats
            result['success'] = True
        
        # Handle add_product intent - actually add to database
        if result.get('intent') == 'add_product':
            product_data = result.get('data', {})
            print(f"DEBUG: Product data from AI: {product_data}")  # Debug logging
            try:
                # Validate required fields
                product_name = product_data.get('name')
                print(f"DEBUG: Product name extracted: {product_name}, type: {type(product_name)}")  # Debug logging
                # Handle None or empty string
                if not product_name or (isinstance(product_name, str) and product_name.strip() == ''):
                    result['response_text'] = "❌ Product name is required. Please specify a product name. For example: 'Add product Milk price 50'"
                    result['success'] = False
                else:
                    # Verify seller exists using query (more reliable than db.session.get)
                    seller = Seller.query.filter_by(s_id=session['user_id']).first()
                    if not seller:
                        result['response_text'] = f"❌ Seller with ID '{session['user_id']}' not found. Please log in again."
                        result['success'] = False
                    else:
                        # Generate product ID
                        new_product_id = generate_next_product_id()
                        
                        # Get and validate price
                        price = product_data.get('price', 0)
                        try:
                            price_decimal = Decimal(str(price)) if price else Decimal('0')
                        except (ValueError, TypeError):
                            price_decimal = Decimal('0')
                        
                        # Get and validate stock
                        stock = product_data.get('stock', 0)
                        try:
                            stock_int = int(stock) if stock else 0
                        except (ValueError, TypeError):
                            stock_int = 0
                        
                        # Create product - ensure product_name is a valid string
                        product_name_str = product_name.strip() if isinstance(product_name, str) else (str(product_name) if product_name else '')
                        if not product_name_str:
                            result['response_text'] = "❌ Product name is required. Please specify a product name. For example: 'Add product Milk price 50'"
                            result['success'] = False
                        else:
                            description = product_data.get('description', '')
                            description_str = description.strip() if description and isinstance(description, str) else ''
                            
                            new_product = Product(
                                p_id=new_product_id,
                                p_name=product_name_str,
                                p_price=price_decimal,
                                p_description=description_str,
                                p_stock=stock_int,
                                s_id=session['user_id']
                            )
                            db.session.add(new_product)
                            db.session.commit()
                            
                            # Log activity
                            log_activity('product_added', f'Added product "{product_name_str}" via AI assistant')
                            
                            # Update response
                            result['response_text'] = f"✅ Product '{product_name_str}' has been added successfully! You can view it in the Products tab."
                            result['success'] = True
                            result['product_id'] = new_product_id
                
            except Exception as e:
                db.session.rollback()
                error_msg = str(e)
                # Provide more user-friendly error messages
                if 'foreign key constraint' in error_msg.lower():
                    result['response_text'] = f"❌ Failed to add product: Seller account issue. Please try logging in again."
                elif "'NoneType' object has no attribute" in error_msg:
                    result['response_text'] = f"❌ Failed to add product: Missing product information. Please provide product name, price, and other details. Example: 'Add product Milk price 50 stock 100'"
                else:
                    result['response_text'] = f"❌ Failed to add product: {error_msg}"
                result['success'] = False
                print(f"Product addition error: {e}")  # Debug logging
                import traceback
                traceback.print_exc()  # Print full traceback for debugging
        
        # Handle add_customer intent - actually add to database
        elif result.get('intent') == 'add_customer':
            customer_data = result.get('data', {})
            try:
                # Validate session
                if 'user_id' not in session:
                    result['response_text'] = "❌ Session expired. Please log in again."
                    result['success'] = False
                    return jsonify(result)
                
                # Validate required fields - safely handle None values
                name_raw = customer_data.get('name')
                email_raw = customer_data.get('email')
                
                customer_name = (name_raw or '').strip() if name_raw else ''
                customer_email = (email_raw or '').strip() if email_raw else ''
                
                if not customer_name:
                    result['response_text'] = "❌ Customer name is required. Please specify a customer name. Example: 'Add customer John Doe email john@example.com'"
                    result['success'] = False
                elif not customer_email:
                    result['response_text'] = "❌ Customer email is required. Please specify an email address. Example: 'Add customer John Doe email john@example.com'"
                    result['success'] = False
                else:
                    # Check if customer email already exists
                    existing = Customer.query.filter_by(c_email=customer_email).first()
                    if existing:
                        result['response_text'] = f"❌ Customer with email '{customer_email}' already exists!"
                        result['success'] = False
                    else:
                        # Verify seller exists
                        seller = Seller.query.filter_by(s_id=session['user_id']).first()
                        if not seller:
                            result['response_text'] = f"❌ Seller account not found. Please log in again."
                            result['success'] = False
                        else:
                            # Generate customer ID safely
                            customer_id = generate_next_customer_id()
                            
                            # Safely handle optional fields (phone and address)
                            phone_raw = customer_data.get('phone')
                            address_raw = customer_data.get('address')
                            
                            phone_value = (phone_raw or '').strip() if phone_raw else ''
                            address_value = (address_raw or '').strip() if address_raw else ''
                            
                            # Create customer with all required fields
                            new_customer = Customer(
                                c_id=customer_id,
                                c_name=customer_name,
                                c_email=customer_email,
                                c_phone_no=phone_value,
                                c_address=address_value,
                                password='',
                                s_id=session['user_id']  # Always set s_id
                            )
                            db.session.add(new_customer)
                            db.session.commit()
                            
                            # Log activity
                            log_activity('customer_created', f'Added customer "{customer_name}" via AI assistant')
                            
                            # Update response
                            result['response_text'] = f"✅ Customer '{customer_name}' has been added successfully! You can view them in the Customers tab."
                            result['success'] = True
                            result['customer_id'] = customer_id
                    
            except Exception as e:
                db.session.rollback()
                error_msg = str(e)
                if 'foreign key constraint' in error_msg.lower():
                    result['response_text'] = "❌ Failed to add customer: Seller account issue. Please try logging in again."
                elif 'unique constraint' in error_msg.lower() or 'duplicate' in error_msg.lower():
                    result['response_text'] = f"❌ Failed to add customer: Email already exists."
                else:
                    result['response_text'] = f"❌ Failed to add customer: {error_msg}"
                result['success'] = False
                print(f"Customer addition error: {e}")
                import traceback
                traceback.print_exc()
        # Handle db_operation intent - perform updates or deletes
        elif result.get('intent') == 'db_operation':
            op_data = result.get('data', {})
            operation = op_data.get('operation')
            s_id = session['user_id']
            
            try:
                if operation == 'update_invoice_status':
                    inv_no = op_data.get('invoice_no')
                    new_status = op_data.get('status')
                    if not inv_no or not new_status:
                        result['response_text'] = "❌ Missing invoice number or status for update."
                        result['success'] = False
                    else:
                        invoice = find_invoice_by_no(inv_no, s_id, user_text)
                        if not invoice:
                            result['response_text'] = f"❌ Invoice/Bill '{inv_no}' not found."
                            result['success'] = False
                        else:
                            old_status = invoice.status
                            # If marking as cancelled, restore stock
                            if new_status == 'cancelled' and old_status != 'cancelled':
                                restore_stock_on_cancellation(invoice)
                            invoice.status = new_status.lower()
                            db.session.commit()
                            log_activity('invoice_updated', f'Updated status of invoice "{invoice.invoice_no}" to {new_status} via AI')
                            result['response_text'] = f"✅ Invoice {invoice.invoice_no} has been updated to {new_status} status."
                            result['success'] = True
                            
                elif operation == 'update_invoice_due_date':
                    inv_no = op_data.get('invoice_no')
                    due_date_str = op_data.get('due_date')
                    if not inv_no or not due_date_str:
                        result['response_text'] = "❌ Missing invoice number or due date."
                        result['success'] = False
                    else:
                        invoice = find_invoice_by_no(inv_no, s_id, user_text)
                        if not invoice:
                            result['response_text'] = f"❌ Invoice/Bill '{inv_no}' not found."
                            result['success'] = False
                        else:
                            try:
                                parsed_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
                                invoice.due_date = parsed_date
                                db.session.commit()
                                log_activity('invoice_updated', f'Updated due date of invoice "{invoice.invoice_no}" to {due_date_str} via AI')
                                result['response_text'] = f"✅ Updated due date of invoice {invoice.invoice_no} to {due_date_str}."
                                result['success'] = True
                            except ValueError:
                                result['response_text'] = "❌ Invalid date format. Use YYYY-MM-DD."
                                result['success'] = False
                                
                elif operation == 'delete_invoice':
                    inv_no = op_data.get('invoice_no')
                    if not inv_no:
                        result['response_text'] = "❌ Missing invoice number to delete."
                        result['success'] = False
                    else:
                        invoice = find_invoice_by_no(inv_no, s_id, user_text)
                        if not invoice:
                            result['response_text'] = f"❌ Invoice/Bill '{inv_no}' not found."
                            result['success'] = False
                        else:
                            # Restore stock if deleting an active (non-cancelled) invoice
                            if invoice.status != 'cancelled':
                                restore_stock_on_cancellation(invoice)
                                
                            original_file = invoice.original_file
                            processed_file = invoice.processed_file
                            actual_inv_no = invoice.invoice_no
                             
                            db.session.delete(invoice)
                            db.session.commit()
                             
                            # Clean up files from storage to save space
                            if original_file:
                                delete_file_from_storage(original_file)
                            if processed_file:
                                delete_file_from_storage(processed_file)
                                
                            log_activity('invoice_deleted', f'Deleted invoice "{actual_inv_no}" via AI')
                            result['response_text'] = f"✅ Deleted invoice {actual_inv_no} successfully."
                            result['success'] = True
                            
                elif operation == 'delete_product':
                    prod_name = op_data.get('product_name')
                    if not prod_name:
                        result['response_text'] = "❌ Missing product name to delete."
                        result['success'] = False
                    else:
                        product = Product.query.filter(Product.s_id == s_id, Product.p_name.like(f"%{prod_name}%")).first()
                        if not product:
                            result['response_text'] = f"❌ Product '{prod_name}' not found."
                            result['success'] = False
                        else:
                            p_name = product.p_name
                            db.session.delete(product)
                            db.session.commit()
                            log_activity('product_deleted', f'Deleted product "{p_name}" via AI')
                            result['success'] = True
                            
                elif operation == 'delete_customer':
                    cust_name = op_data.get('customer_name')
                    if not cust_name:
                        result['response_text'] = "❌ Missing customer name to delete."
                        result['success'] = False
                    else:
                        customer = Customer.query.filter(Customer.s_id == s_id, Customer.c_name.like(f"%{cust_name}%")).first()
                        if not customer:
                            result['response_text'] = f"❌ Customer '{cust_name}' not found."
                            result['success'] = False
                        else:
                            c_name = customer.c_name
                            db.session.delete(customer)
                            db.session.commit()
                            log_activity('customer_deleted', f'Deleted customer "{c_name}" via AI')
                            result['success'] = True
                            
                elif operation == 'update_product_price':
                    prod_name = op_data.get('product_name')
                    new_price = op_data.get('price')
                    if not prod_name or new_price is None:
                        result['response_text'] = "❌ Missing product name or price value for update."
                        result['success'] = False
                    else:
                        product = Product.query.filter(Product.s_id == s_id, Product.p_name.like(f"%{prod_name}%")).first()
                        if not product:
                            result['response_text'] = f"❌ Product '{prod_name}' not found."
                            result['success'] = False
                        else:
                            product.p_price = Decimal(str(new_price))
                            db.session.commit()
                            log_activity('product_updated', f'Updated price of product "{product.p_name}" to ₹{new_price} via AI')
                            result['success'] = True
                            
                elif operation == 'update_product_stock':
                    prod_name = op_data.get('product_name')
                    new_stock = op_data.get('stock')
                    if not prod_name or new_stock is None:
                        result['response_text'] = "❌ Missing product name or stock value for update."
                        result['success'] = False
                    else:
                        product = Product.query.filter(Product.s_id == s_id, Product.p_name.like(f"%{prod_name}%")).first()
                        if not product:
                            result['response_text'] = f"❌ Product '{prod_name}' not found."
                            result['success'] = False
                        else:
                            product.p_stock = int(new_stock)
                            db.session.commit()
                            log_activity('product_updated', f'Updated stock of product "{product.p_name}" to {new_stock} via AI')
                            result['success'] = True
                            
                elif operation == 'update_customer_details':
                    cust_name = op_data.get('customer_name')
                    phone = op_data.get('phone')
                    address = op_data.get('address')
                    email = op_data.get('email')
                    if not cust_name:
                        result['response_text'] = "❌ Missing customer name for details update."
                        result['success'] = False
                    else:
                        customer = Customer.query.filter(Customer.s_id == s_id, Customer.c_name.like(f"%{cust_name}%")).first()
                        if not customer:
                            result['response_text'] = f"❌ Customer '{cust_name}' not found."
                            result['success'] = False
                        else:
                            if phone is not None:
                                customer.c_phone_no = str(phone)
                            if address is not None:
                                customer.c_address = str(address)
                            if email is not None:
                                customer.c_email = str(email)
                            db.session.commit()
                            log_activity('customer_updated', f'Updated contact details for customer "{customer.c_name}" via AI')
                            result['success'] = True
                            
                else:
                    result['response_text'] = "❌ Unknown database operation requested."
                    result['success'] = False
                    
            except Exception as op_err:
                db.session.rollback()
                print(f"Error executing db_operation: {op_err}")
                result['response_text'] = f"❌ Failed to execute action: {str(op_err)}"
                result['success'] = False
        
        # Save assistant message to persistent DB
        db.session.add(ChatMessage(s_id=session['user_id'], role='model', content=result.get('response_text', '')))
        db.session.commit()
        
        return jsonify(result)
    except Exception as e:
        print(f"AI Processing Error: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e), 'success': False}), 500

@app.errorhandler(500)
def handle_internal_error(error):
    flash('An unexpected error occurred. Please try again later.', 'error')
    return redirect(url_for('seller_dashboard'))


def auto_seed():
    """Auto-seed demo data. Checks by specific demo email so it re-seeds if missing."""
    try:
        # Check specifically if our demo seller exists
        demo_seller = Seller.query.filter_by(s_email='demo@invoiceai.com').first()
        if demo_seller:
            print("Demo data already exists, skipping auto-seed.")
            return

        from decimal import Decimal
        from datetime import datetime, date, timedelta

        print("Seeding rich demo data...")

        # ── Seller ──────────────────────────────────────────────
        seller = Seller(
            s_id="DEMO01",
            s_name="TechVault Pvt Ltd",
            s_email="demo@invoiceai.com",
            s_address="42 Sector 18, Cyber City, Gurgaon, Haryana 122002",
            s_phone="9876543210"
        )
        seller.set_password("demo123")
        db.session.add(seller)
        db.session.commit()
        print("  ✓ Seller created: demo@invoiceai.com / demo123")

        # ── Products ─────────────────────────────────────────────
        products_data = [
            ("DP001", "Wireless Mouse Pro",       1299.00, "Ergonomic 2.4GHz wireless mouse with 7 buttons and DPI switcher.", 60),
            ("DP002", "Mechanical Keyboard RGB",  3499.00, "TKL mechanical keyboard with Cherry MX switches and per-key RGB.", 20),
            ("DP003", "4K Monitor 27\"",          24999.00, "27-inch 4K UHD IPS panel, 144Hz, HDR400, USB-C.",                 8),
            ("DP004", "USB-C Docking Station",    5999.00, "12-in-1 USB-C hub with dual HDMI, Ethernet, SD card reader.",     15),
            ("DP005", "Noise Cancelling Headphones", 8999.00, "Over-ear ANC headphones, 30h battery, Bluetooth 5.2.",          30),
            ("DP006", "Webcam 1080p HD",          2199.00, "Full HD webcam with built-in ring light and privacy cover.",      45),
            ("DP007", "Laptop Stand Aluminium",    999.00, "Adjustable 6-angle aluminium laptop riser, foldable.",            50),
            ("DP008", "External SSD 1TB",         6499.00, "Portable NVMe SSD, 1050MB/s read, USB 3.2 Gen2.",                25),
        ]
        for p_id, name, price, desc, stock in products_data:
            db.session.add(Product(p_id=p_id, p_name=name, p_price=Decimal(str(price)),
                                   p_description=desc, p_stock=stock, s_id="DEMO01"))
        db.session.commit()
        print("  ✓ 8 products created")

        # ── Customers ─────────────────────────────────────────────
        customers_data = [
            ("DC001", "Arjun Mehta",     "arjun.mehta@gmail.com",    "9911223344", "New Delhi"),
            ("DC002", "Priya Sharma",    "priya.sharma@hotmail.com", "9922334455", "Mumbai"),
            ("DC003", "Rahul Gupta",     "rahul.gupta@yahoo.com",    "9933445566", "Bangalore"),
            ("DC004", "Sneha Reddy",     "sneha.reddy@outlook.com",  "9944556677", "Hyderabad"),
            ("DC005", "Vikram Singh",    "vikram.singh@gmail.com",   "9955667788", "Pune"),
            ("DC006", "Anjali Patel",    "anjali.patel@gmail.com",   "9966778899", "Ahmedabad"),
            ("DC007", "Karan Joshi",     "karan.joshi@gmail.com",    "9977889900", "Kolkata"),
            ("DC008", "Demo Customer",   "customer@example.com",     "9999999999", "Chennai"),
        ]
        for c_id, name, email, phone, addr in customers_data:
            c = Customer(c_id=c_id, c_name=name, c_email=email, c_phone_no=phone,
                         c_address=addr, s_id="DEMO01")
            c.set_password("pass123")
            db.session.add(c)
        db.session.commit()
        print("  ✓ 8 customers created")

        # ── Invoices with Items ────────────────────────────────────
        today = date.today()

        def make_invoice(inv_no, cust_id, status, days_ago, items_list, tax_pct=18):
            inv_date = datetime.utcnow() - timedelta(days=days_ago)
            if status == 'overdue':
                due = today - timedelta(days=days_ago - 30) if days_ago > 30 else today - timedelta(days=5)
            elif status == 'pending':
                due = today + timedelta(days=30 - days_ago) if days_ago < 30 else today + timedelta(days=5)
            else:
                due = today - timedelta(days=days_ago - 15)
            subtotal = sum(Decimal(str(price)) * qty - Decimal(str(disc)) for price, qty, disc in items_list)
            tax_amt  = (subtotal * Decimal(str(tax_pct))) / Decimal('100')
            total    = subtotal + tax_amt
            inv = Invoice(invoice_no=inv_no, invoice_datetime=inv_date, due_date=due,
                          status=status, tax=tax_amt.quantize(Decimal('0.01')),
                          amount=total.quantize(Decimal('0.01')), s_id="DEMO01", c_id=cust_id)
            db.session.add(inv)
            db.session.flush()
            for price, qty, disc in items_list:
                # find matching product
                prod = Product.query.filter_by(p_price=Decimal(str(price)), s_id="DEMO01").first()
                if prod:
                    db.session.add(InvoiceItem(invoice_no=inv_no, p_id=prod.p_id,
                                               item_quantity=qty, discount=Decimal(str(disc))))

        # Paid invoices (revenue already collected)
        make_invoice("INV-2024-001", "DC001", "paid",    90, [(1299, 2, 0),   (999, 1, 0)])
        make_invoice("INV-2024-002", "DC002", "paid",    85, [(3499, 1, 200), (2199, 1, 0)])
        make_invoice("INV-2024-003", "DC003", "paid",    80, [(24999, 1, 0)])
        make_invoice("INV-2024-004", "DC004", "paid",    75, [(1299, 3, 150), (5999, 1, 0)])
        make_invoice("INV-2024-005", "DC005", "paid",    70, [(6499, 2, 500)])
        make_invoice("INV-2024-006", "DC001", "paid",    65, [(8999, 1, 0),   (999, 2, 0)])
        make_invoice("INV-2024-007", "DC006", "paid",    10, [(3499, 2, 0),   (2199, 1, 0)])  # 10 days ago (this month)
        make_invoice("INV-2024-008", "DC002", "paid",    55, [(5999, 1, 0),   (1299, 2, 0)])
        make_invoice("INV-2024-009", "DC007", "paid",    45, [(24999, 1, 2000)])
        make_invoice("INV-2024-010", "DC003", "paid",    25, [(6499, 1, 0),   (999, 3, 0)])   # 25 days ago (this month)
        make_invoice("INV-2024-011", "DC004", "paid",    15, [(8999, 1, 500), (2199, 2, 0)])  # 15 days ago (this month)
        make_invoice("INV-2024-012", "DC005", "paid",    5, [(3499, 1, 0),   (1299, 1, 0)])   # 5 days ago (this month)

        # Pending invoices (awaiting payment)
        make_invoice("INV-2025-001", "DC001", "pending", 20, [(5999, 1, 0),   (999, 2, 0)])
        make_invoice("INV-2025-002", "DC006", "pending", 15, [(24999, 1, 0)])
        make_invoice("INV-2025-003", "DC007", "pending", 10, [(3499, 2, 300)])
        make_invoice("INV-2025-004", "DC008", "pending",  5, [(8999, 1, 0),   (1299, 3, 0)])
        make_invoice("INV-2025-005", "DC002", "pending",  3, [(6499, 1, 0)])

        # Overdue invoices
        make_invoice("INV-OD-001", "DC003", "overdue", 50, [(24999, 1, 0)])
        make_invoice("INV-OD-002", "DC004", "overdue", 45, [(8999, 1, 0), (5999, 1, 0)])
        make_invoice("INV-OD-003", "DC005", "overdue", 38, [(3499, 2, 0)])

        db.session.commit()
        print("  ✓ 20 invoices created (12 paid, 5 pending, 3 overdue)")

        # ── Activities ───────────────────────────────────────────
        activities = [
            ("invoice_created",  'Created invoice INV-2025-004 for Demo Customer'),
            ("invoice_created",  'Created invoice INV-2025-003 for Karan Joshi'),
            ("customer_created", 'Added new customer "Demo Customer"'),
            ("product_added",    'Added product "External SSD 1TB"'),
            ("invoice_paid",     'Invoice INV-2024-012 marked as paid'),
            ("invoice_paid",     'Invoice INV-2024-011 marked as paid'),
        ]
        for act_type, desc in activities:
            db.session.add(Activity(user_id="DEMO01", user_role="seller",
                                    action_type=act_type, description=desc))
        db.session.commit()

        print("Auto-seed complete! 🎉")
        print("  Login → demo@invoiceai.com / demo123")
        print("  Customer login → customer@example.com / pass123")
    except Exception as e:
        db.session.rollback()
        import traceback
        traceback.print_exc()
        print(f"Auto-seed failed: {e}")


# Create database tables on startup (runs with both gunicorn and python app.py)
with app.app_context():
    migrate_database()
    db.create_all()
    auto_seed()

if __name__ == '__main__':
    import os
    port = int(os.environ.get('PORT', 5000))
    app.run(debug=True, host='0.0.0.0', port=port)


