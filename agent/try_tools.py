from tools import read_code, get_commit_changes

print(read_code.invoke({"name": "/payments"}))
print("-----")
print(read_code.invoke({"name": "charge_card"}))
print("-----")
print(get_commit_changes.invoke({"commit": "9290732"}))