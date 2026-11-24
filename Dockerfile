FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt ./
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir --require-hashes -r requirements.txt && useradd --create-home --uid 10001 app
COPY . .
# collectstatic 必须以生产模式运行才会生成静态文件 manifest（Whitenoise 运行时需要）。
# 这里只注入构建期占位密钥以满足 settings 的导入校验：collectstatic 不连接数据库、
# 也不会用这些值加密任何数据；运行时一律使用 compose 注入的真实环境变量。
RUN APP_ENV=production APP_ORIGIN='https://collectstatic.invalid' \
    SECRET_KEY='build-time-collectstatic-placeholder-secret-key-0123456789-0123456789' \
    DATA_KEY='YnVpbGQtdGltZS1jb2xsZWN0c3RhdGljLW9ubHktMzI=' \
    VOUCHER_PEPPER='build-time-collectstatic-placeholder-pepper-0123456789-0123456789' \
    DATABASE_URL='postgresql://build:build@localhost:5432/build' \
    python manage.py collectstatic --noinput && rm -f .local-secrets.json && chown -R app:app /app
ENV APP_ENV=production
USER app
EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "30", "--no-control-socket", "--access-logfile", "-", "--error-logfile", "-"]
