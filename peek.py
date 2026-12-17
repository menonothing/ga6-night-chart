import re, requests
u = input("chart link: ").strip()
r = requests.get(u, timeout=30)
b = r.text
print(r.status_code, r.headers.get("content-type"), len(b))
b = re.sub(r"quizSign=\S+", "quizSign=X", b)
b = b.replace("24f2008930", "ID")
print(b[:1500])
