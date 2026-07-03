from api_extras import call_gemini, LAST_GEMINI_STATUS
r = call_gemini('Say hello', 'Return plain text: hello')
print('Gemini result:', repr(r))
print('LAST_GEMINI_STATUS:', LAST_GEMINI_STATUS)
