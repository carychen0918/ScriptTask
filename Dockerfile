FROM python:3.12-slim

WORKDIR /app
COPY app ./app
COPY web ./web
COPY run.py ./

ENV PYTHONUNBUFFERED=1
EXPOSE 8731
VOLUME ["/app/data"]

CMD ["python", "run.py", "--host", "0.0.0.0", "--port", "8731", "--no-window"]
