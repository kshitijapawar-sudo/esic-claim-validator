import fitz
import re
import sqlite3
import os

CGHS_NEW_DB_PATH = os.path.join(os.path.dirname(__file__), "config", "cghs_new.sqlite")
CGHS_OLD_DB_PATH = os.path.join(os.path.dirname(__file__), "config", "cghs_old.sqlite")

def update_db(db_path, data_rows):
    print(f"Updating {db_path}...")
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    
    # We assume the table is `cghs_items`
    # Schema: cghs_code, procedure_name, rate_non_nabh_inr, rate_nabh_inr
    try:
        # Create table if it doesn't exist just in case
        c.execute("""
            CREATE TABLE IF NOT EXISTS cghs_items (
                cghs_code TEXT PRIMARY KEY,
                procedure_name TEXT,
                rate_non_nabh_inr REAL,
                rate_nabh_inr REAL
            )
        """)
        
        inserted = 0
        updated = 0
        for code, name, non_nabh, nabh in data_rows:
            # Check if exists
            c.execute("SELECT cghs_code FROM cghs_items WHERE cghs_code = ?", (code,))
            exists = c.fetchone()
            
            if exists:
                c.execute("""
                    UPDATE cghs_items 
                    SET procedure_name = ?, rate_non_nabh_inr = ?, rate_nabh_inr = ?
                    WHERE cghs_code = ?
                """, (name, non_nabh, nabh, code))
                updated += 1
            else:
                c.execute("""
                    INSERT INTO cghs_items (cghs_code, procedure_name, rate_non_nabh_inr, rate_nabh_inr)
                    VALUES (?, ?, ?, ?)
                """, (code, name, non_nabh, nabh))
                inserted += 1
                
        conn.commit()
        print(f"Success! Inserted: {inserted}, Updated: {updated}")
    except Exception as e:
        print(f"Error updating DB: {e}")
    finally:
        conn.close()

def parse_pdf(pdf_path):
    print(f"Parsing PDF: {pdf_path}")
    doc = fitz.open(pdf_path)
    
    data_rows = []
    
    # Common pattern for rate rows:
    # (Optional Sr.No) (CGHS Code like 12.1 or 01) (Procedure Name) (Non NABH Number) (NABH Number)
    # We will just capture anything that ends with two numbers.
    # CGHS code might be a word or numbers.
    
    pattern = re.compile(r'^(\S+)\s+(.+?)\s+([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)$')
    
    # We will reconstruct lines because pdf sometimes breaks lines arbitrarily
    # Wait, simple line-by-line regex:
    
    for page in doc:
        text = page.get_text()
        lines = text.split('\n')
        
        buffer = []
        for line in lines:
            line = line.strip()
            if not line: continue
            
            # Remove purely numeric "Sr. No." at start if it's there
            line = re.sub(r'^\d+\s+', '', line)
            
            match = pattern.match(line)
            if match:
                code, name, non_nabh, nabh = match.groups()
                # Ensure they are numbers
                try:
                    non_nabh_val = float(non_nabh.replace(',', ''))
                    nabh_val = float(nabh.replace(',', ''))
                    # Skip if it's a header like "CGHS Code" -> won't parse as float
                    data_rows.append((code.strip(), name.strip(), non_nabh_val, nabh_val))
                except ValueError:
                    pass
            else:
                # If it didn't match, maybe the name is split across lines. 
                # For simplicity, we just look for exact single-line matches or 
                # we can use a more relaxed approach. Let's try relaxed approach:
                # If it has 2 numbers at the end
                alt_match = re.search(r'(.*?)\s+([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)$', line)
                if alt_match:
                    prefix, n1, n2 = alt_match.groups()
                    try:
                        v1 = float(n1.replace(',', ''))
                        v2 = float(n2.replace(',', ''))
                        
                        # Extract code from prefix
                        parts = prefix.strip().split()
                        if len(parts) >= 2:
                            code = parts[0]
                            name = " ".join(parts[1:])
                            data_rows.append((code, name, v1, v2))
                    except ValueError:
                        pass
                        
    doc.close()
    
    print(f"Extracted {len(data_rows)} valid rate entries from PDF.")
    return data_rows

if __name__ == "__main__":
    pdf_path = r"C:\Users\kshit\Downloads\esic files\GA_12-06-2023_20.pdf"
    rows = parse_pdf(pdf_path)
    if rows:
        update_db(CGHS_NEW_DB_PATH, rows)
        update_db(CGHS_OLD_DB_PATH, rows)
    else:
        print("No rows found. Check the regex logic.")
