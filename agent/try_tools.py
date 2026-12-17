from tools import search_logs

print(search_logs.invoke({"path": "/payments", "errors_only": True, "limit": 3}))
print("-----")
print(search_logs.invoke({"request_id": "c45750c0"}))