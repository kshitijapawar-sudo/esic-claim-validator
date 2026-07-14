import os
import uuid
import datetime
import asyncio
from fastapi import FastAPI, UploadFile, File, BackgroundTasks, Request
from fastapi.responses import HTMLResponse, FileResponse
import uvicorn
import shutil

from batch_processor import process_claims_group, generate_excel_summary
from database import AsyncSessionLocal, engine, Base

app = FastAPI(title="ESIC Batch Validator - Simplified")

# In-memory tracking
JOBS = {}

@app.on_event("startup")
async def startup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    os.makedirs("exports", exist_ok=True)
    os.makedirs("uploads", exist_ok=True)

@app.get("/", response_class=HTMLResponse)
async def get_index():
    return """
    <!DOCTYPE html>
    <html>
    <head>
        <title>ESIC Claim Validator - Batch Mode</title>
        <style>
            body { font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: #f4f6f8; margin: 0; padding: 40px; color: #333; }
            .container { max-width: 800px; margin: 0 auto; background: white; padding: 30px; border-radius: 12px; box-shadow: 0 4px 12px rgba(0,0,0,0.1); }
            h1 { color: #2c3e50; font-size: 24px; margin-top: 0; }
            p { color: #7f8c8d; font-size: 15px; }
            .drop-zone { border: 2px dashed #3498db; padding: 40px; text-align: center; border-radius: 8px; background: #ebf5fb; cursor: pointer; transition: all 0.2s; margin: 20px 0; }
            .drop-zone:hover { background: #d6eaf8; }
            .btn { background: #3498db; color: white; border: none; padding: 12px 24px; font-size: 16px; border-radius: 6px; cursor: pointer; font-weight: bold; width: 100%; transition: background 0.2s; }
            .btn:hover { background: #2980b9; }
            .btn:disabled { background: #bdc3c7; cursor: not-allowed; }
            .status { margin-top: 20px; font-weight: 500; }
            #fileList { text-align: left; margin: 15px 0; font-size: 14px; max-height: 150px; overflow-y: auto; color: #555; }
        </style>
    </head>
    <body>
        <div class="container">
            <h1>ESIC Claim Validator (Batch Mode)</h1>
            <p>Upload multiple ZIP files at once. The system will process all claims and generate a single combined Excel report.</p>
            
            <form id="uploadForm">
                <div class="drop-zone" onclick="document.getElementById('fileInput').click()">
                    <span style="font-size: 32px;">📂</span><br/>
                    <strong>Click to select ZIP files</strong><br/>
                    <span style="font-size: 13px;">(You can select multiple files at once)</span>
                </div>
                <input type="file" id="fileInput" accept=".zip" multiple style="display: none;" onchange="updateFileList()" />
                <div id="fileList"></div>
                <button type="submit" class="btn" id="submitBtn" disabled>Process Batch</button>
            </form>
            
            <div id="statusArea" class="status"></div>
        </div>

        <script>
            let selectedFiles = [];
            
            function updateFileList() {
                const input = document.getElementById('fileInput');
                selectedFiles = Array.from(input.files);
                const list = document.getElementById('fileList');
                
                if (selectedFiles.length > 0) {
                    list.innerHTML = '<strong>Selected ' + selectedFiles.length + ' files:</strong><br/>' + 
                        selectedFiles.map(f => '• ' + f.name).join('<br/>');
                    document.getElementById('submitBtn').disabled = false;
                } else {
                    list.innerHTML = '';
                    document.getElementById('submitBtn').disabled = true;
                }
            }

            document.getElementById('uploadForm').onsubmit = async (e) => {
                e.preventDefault();
                if (selectedFiles.length === 0) return;
                
                const btn = document.getElementById('submitBtn');
                const status = document.getElementById('statusArea');
                btn.disabled = true;
                btn.innerText = 'Uploading & Queuing...';
                status.innerHTML = '<span style="color: #f39c12;">Uploading ' + selectedFiles.length + ' ZIP files...</span>';
                
                const fd = new FormData();
                for (let f of selectedFiles) {
                    fd.append('zipfiles', f);
                }
                
                try {
                    const res = await fetch('/api/batch-submit', {
                        method: 'POST',
                        body: fd
                    });
                    const data = await res.json();
                    
                    if (data.batch_id) {
                        pollStatus(data.batch_id);
                    } else {
                        status.innerHTML = '<span style="color: #e74c3c;">Error: ' + data.detail + '</span>';
                        btn.disabled = false;
                        btn.innerText = 'Process Batch';
                    }
                } catch (err) {
                    status.innerHTML = '<span style="color: #e74c3c;">Network Error: ' + err.message + '</span>';
                    btn.disabled = false;
                    btn.innerText = 'Process Batch';
                }
            };
            
            async function pollStatus(batchId) {
                const status = document.getElementById('statusArea');
                const btn = document.getElementById('submitBtn');
                
                const iv = setInterval(async () => {
                    try {
                        const res = await fetch('/api/batch-status/' + batchId);
                        const data = await res.json();
                        
                        if (data.status === 'processing') {
                            btn.innerText = 'Processing (' + data.processed + ' / ' + data.total + ' claims)...';
                            status.innerHTML = '<span style="color: #3498db;">Validation in progress. Please wait...</span>';
                        } else if (data.status === 'completed') {
                            clearInterval(iv);
                            btn.disabled = false;
                            btn.innerText = 'Process Another Batch';
                            
                            status.innerHTML = '<span style="color: #27ae60;">✅ Processing complete!</span><br/>' +
                                '<a href="' + data.download_url + '" style="display:inline-block; margin-top:15px; padding:10px 20px; background:#2ecc71; color:white; text-decoration:none; border-radius:5px; font-weight:bold;">📥 Download Combined Excel Report</a>';
                        } else if (data.status === 'failed') {
                            clearInterval(iv);
                            btn.disabled = false;
                            btn.innerText = 'Process Batch';
                            status.innerHTML = '<span style="color: #e74c3c;">❌ Error: ' + data.error + '</span>';
                        }
                    } catch (err) {}
                }, 3000);
            }
        </script>
    </body>
    </html>
    """

async def background_batch_worker(batch_id: str, grouped_files: dict):
    JOBS[batch_id]["status"] = "processing"
    
    results = []
    rule_set = "ESIC Rules"
    hospital_name = "Multiple Hospitals"
    priority = "Normal"
    
    try:
        async with AsyncSessionLocal() as db:
            for claim_id, file_list in grouped_files.items():
                try:
                    result = await process_claims_group(
                        claim_id=claim_id,
                        files_list=file_list,
                        rule_set=rule_set,
                        hospital_name=hospital_name,
                        priority=priority,
                        db=db,
                        on_file_start=lambda f: None,
                        batch_id=batch_id
                    )
                    results.append(result)
                except Exception as e:
                    print(f"Error on claim {claim_id}: {e}")
                
                JOBS[batch_id]["processed_claims"] += 1
            await db.commit()

        excel_path = os.path.join("exports", f"{batch_id}_formatted.xlsx")
        generate_excel_summary(results, excel_path)
        
        JOBS[batch_id]["status"] = "completed"
        JOBS[batch_id]["download_url"] = f"/api/batch-download/{batch_id}"
        
    except Exception as e:
        JOBS[batch_id]["status"] = "failed"
        JOBS[batch_id]["error"] = str(e)


@app.post("/api/batch-submit")
async def submit_batch(background_tasks: BackgroundTasks, zipfiles: list[UploadFile] = File(...)):
    import zipfile
    import io
    
    grouped_files = {}
    
    for upload in zipfiles:
        if not upload.filename.lower().endswith('.zip'):
            continue
        
        content = await upload.read()
        claim_id = upload.filename.lower().replace(".zip", "")
        
        if claim_id not in grouped_files:
            grouped_files[claim_id] = []
            
        try:
            with zipfile.ZipFile(io.BytesIO(content), 'r') as z:
                for file_info in z.infolist():
                    if file_info.filename.lower().endswith('.pdf') and not file_info.filename.startswith('__MACOSX'):
                        pdf_content = z.read(file_info.filename)
                        grouped_files[claim_id].append((pdf_content, os.path.basename(file_info.filename)))
        except Exception as e:
            print(f"Failed to unzip {upload.filename}: {e}")

    if not grouped_files:
        return {"error": "No valid PDFs found in uploaded ZIPs."}

    batch_id = f"VFY-{datetime.date.today().strftime('%Y%m%d')}-COMBINED-{uuid.uuid4().hex[:4].upper()}"
    
    JOBS[batch_id] = {
        "status": "queued",
        "total_claims": len(grouped_files),
        "processed_claims": 0,
        "error": None
    }
    
    background_tasks.add_task(background_batch_worker, batch_id, grouped_files)
    
    return {"batch_id": batch_id}

@app.get("/api/batch-status/{batch_id}")
async def get_status(batch_id: str):
    if batch_id not in JOBS:
        return {"status": "not_found"}
    job = JOBS[batch_id]
    return {
        "status": job["status"],
        "total": job["total_claims"],
        "processed": job["processed_claims"],
        "download_url": job.get("download_url"),
        "error": job["error"]
    }

@app.get("/api/batch-download/{batch_id}")
async def download_excel(batch_id: str):
    excel_path = os.path.join("exports", f"{batch_id}_formatted.xlsx")
    if os.path.exists(excel_path):
        return FileResponse(excel_path, filename=f"{batch_id}_formatted.xlsx")
    return {"error": "File not found"}

if __name__ == "__main__":
    print("Starting Simplified Batch Web UI on http://localhost:8001")
    uvicorn.run(app, host="0.0.0.0", port=8001)
