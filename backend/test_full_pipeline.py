"""Full end-to-end test of claim processing pipeline."""
import zipfile, io, os, sys, asyncio
sys.path.insert(0, '.')
env = open('.env').read()
for line in env.splitlines():
    if '=' in line and not line.startswith('#'):
        k, _, v = line.partition('=')
        os.environ[k.strip()] = v.strip()

from pathlib import Path
test_zip = Path('../test_claim_123456.zip')
with zipfile.ZipFile(test_zip) as z:
    files_list = []
    for info in z.infolist():
        if not info.is_dir():
            ext = info.filename.rsplit('.', 1)[-1].lower()
            if ext in ('pdf', 'png', 'jpg', 'jpeg'):
                bname = os.path.basename(info.filename)
                if bname:
                    files_list.append((z.read(info), bname))

print('Files:', [f[1] for f in files_list])
print('File sizes (bytes):', [len(f[0]) for f in files_list])

from batch_processor import smart_extract_text_from_pdf
for fbytes, fname in files_list:
    result = smart_extract_text_from_pdf(fbytes, fname)
    method = result['method']
    pages = result['total_pages']
    text = result['text']
    print(f'\n--- {fname} ({method}, {pages} pages) ---')
    print(text[:1000] if text else 'EMPTY TEXT!')
    print()

# Now run the full process_claims_group
print('\n\n=== RUNNING FULL CLAIM VALIDATION ===')
print('This will use Ollama - may take 2-5 minutes...')

async def run():
    from batch_processor import process_claims_group
    result = await process_claims_group(
        claim_id='123456',
        files_list=files_list,
        rule_set='ESIC Rules',
        hospital_name=None,
        priority='Normal',
        db=None,
        batch_id=None,
    )
    import json
    print('\nVERDICT:', result.get('verdict'))
    print('Claimed:', result.get('claimed_amount'))
    print('Approved:', result.get('approved_amount'))
    print('Deducted:', result.get('deducted_amount'))
    print('Patient:', result.get('patient_name'))
    print('Hospital:', result.get('hospital_name'))
    print('Admission:', result.get('admission_date'))
    print('Discharge:', result.get('discharge_date'))
    print('Stay days:', result.get('stay_days'))
    print('Extraction method:', result.get('extraction_method'))
    print('Time taken:', result.get('time_taken_s'), 's')
    print('\nLine items:')
    for item in result.get('line_items', []):
        print(f"  {item.get('description')}: claimed={item.get('claimed')}, approved={item.get('approved')}, deducted={item.get('deducted')}, reason={item.get('reason', '')[:60]}")
    print('\nRule analysis:')
    for rule, data in result.get('rule_analysis', {}).items():
        if isinstance(data, dict):
            print(f"  {rule}: {data.get('status')} - {data.get('message', '')[:80]}")
    return result

asyncio.run(run())
