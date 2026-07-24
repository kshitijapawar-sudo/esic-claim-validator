import re
content = open('flask_app.py').read()
routes = [m.group(1) for m in re.finditer(r"@app\.route\([\"'](.*?)[\"']\)", content)]
print('\n'.join(routes))
