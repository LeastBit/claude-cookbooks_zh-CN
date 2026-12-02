#!/usr/bin/env python3
"""
SRE 事件响应智能体 notebook 的基础设施安装脚本。

生成基于本地 Docker 的基础设施：
- config/            Docker Compose、Prometheus、数据库初始化、API 服务器环境变量
- services/          FastAPI API 服务器、Dockerfile 与依赖
- scripts/           流量生成器与健康服务模拟器
- hooks/             用于校验智能体写操作的安全钩子脚本
- postmortems/       存放智能体生成的事后复盘报告的目录

用法：
    python infra_setup.py
"""

import os
import stat
from pathlib import Path

for d in ["config", "services", "scripts", "hooks", "postmortems"]:
    os.makedirs(d, exist_ok=True)

# =============================================================================
# DOCKER COMPOSE 配置
# =============================================================================
# 定义完整的服务栈：
#   - postgres:           PostgreSQL 15 数据库，带健康检查
#   - api-server:         查询数据库并暴露 Prometheus 指标的 FastAPI 应用
#   - healthy-services:   模拟健康的 payment-svc
#                         和 auth-svc（用于提供基线指标）
#   - traffic-generator:  向 API 服务器发送约 50 请求/秒，产生持续负载
#   - prometheus:         每 5 秒从 api-server 抓取一次指标
#   - grafana:            可选的可视化面板（可通过 localhost:3000 访问）

Path("config/docker-compose.yml").write_text("""\
services:
  # PostgreSQL 数据库
  postgres:
    image: postgres:15-alpine
    environment:  # 仅用于演示——任何非本地部署都需要修改
      POSTGRES_USER: demo
      POSTGRES_PASSWORD: demo
      POSTGRES_DB: demo
    ports:
      - "5432:5432"
    volumes:
      - ./init.sql:/docker-entrypoint-initdb.d/init.sql
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U demo -d demo"]
      interval: 5s
      timeout: 5s
      retries: 5

  # API 服务器
  api-server:
    build:
      context: ../services
      dockerfile: Dockerfile
    ports:
      - "8080:8080"
    env_file:
      - ./api-server.env
    depends_on:
      postgres:
        condition: service_healthy
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8080/health"]
      interval: 10s
      timeout: 5s
      retries: 3

  # 健康服务指标（模拟 payment-svc、auth-svc）
  healthy-services:
    image: python:3.11-slim
    working_dir: /app
    volumes:
      - ../scripts/healthy_services.py:/app/healthy_services.py
    command: python healthy_services.py
    ports:
      - "8001:8001"
    restart: unless-stopped

  # 流量生成器
  traffic-generator:
    image: python:3.11-slim
    working_dir: /app
    volumes:
      - ../scripts/traffic_generator.py:/app/traffic_generator.py
    command: >
      sh -c "pip install aiohttp && python traffic_generator.py"
    environment:
      - API_HOST=api-server
      - API_PORT=8080
      - REQUESTS_PER_SECOND=50
    depends_on:
      api-server:
        condition: service_healthy
    restart: unless-stopped

  # Prometheus
  prometheus:
    image: prom/prometheus:latest
    ports:
      - "9090:9090"
    volumes:
      - ./prometheus.yml:/etc/prometheus/prometheus.yml
    extra_hosts:
      # 允许 Prometheus 抓取运行在宿主机上的 API 服务器。
      # 需要 Docker Desktop（macOS/Windows），或在 Linux 上使用 --add-host。
      - "host.docker.internal:host-gateway"
    command:
      - '--config.file=/etc/prometheus/prometheus.yml'
      - '--storage.tsdb.path=/prometheus'
      - '--web.enable-lifecycle'
    depends_on:
      - api-server

  # Grafana
  grafana:
    image: grafana/grafana:latest
    ports:
      - "3000:3000"
    environment:
      # 仅用于演示——任何非本地部署都需要修改
      - GF_SECURITY_ADMIN_PASSWORD=demo
      - GF_AUTH_ANONYMOUS_ENABLED=true
      - GF_AUTH_ANONYMOUS_ORG_ROLE=Viewer
    volumes:
      - ./grafana-datasources.yml:/etc/grafana/provisioning/datasources/datasources.yml
    depends_on:
      - prometheus

volumes:
  postgres_data:
""")

# =============================================================================
# API 服务器配置
# =============================================================================
# api-server 容器的环境变量。
# DB_POOL_SIZE 是我们在事故中要操作的关键参数：
#   - 健康值：20（可从容应对并发请求）
#   - 故障值：1 （在负载下导致连接池耗尽）

Path("config/api-server.env").write_text("""\
# API 服务器配置
# 此文件由 api-server 容器读取

# 数据库连接池设置
# docker-compose -f config/docker-compose.yml up --build api-server
DB_POOL_SIZE=20
DB_POOL_TIMEOUT=2

# 数据库连接——仅用于演示，任何非本地部署都需要修改
DB_HOST=postgres
DB_PORT=5432
DB_NAME=demo
DB_USER=demo
DB_PASSWORD=demo

# 服务标识
SERVICE_NAME=api-server
""")

# 配置的已知良好备份（智能体在排查期间可以参考它）
Path("config/api-server.env.backup").write_text("""\
# API 服务器配置 - 已知良好取值
# 可将此作为正确配置的参考

# 数据库连接池设置
DB_POOL_SIZE=20
DB_POOL_TIMEOUT=2

# 数据库连接——仅用于演示，任何非本地部署都需要修改
DB_HOST=postgres
DB_PORT=5432
DB_NAME=demo
DB_USER=demo
DB_PASSWORD=demo

# 服务标识
SERVICE_NAME=api-server
""")

# =============================================================================
# PROMETHEUS 配置
# =============================================================================
# 每 5 秒抓取一次 api-server 的 /metrics 端点。
# 智能体通过 Prometheus 的 HTTP API（localhost:9090）查询，以检查
# 错误率、延迟分位数以及数据库连接池的使用情况。

Path("config/prometheus.yml").write_text("""\
global:
  scrape_interval: 5s
  evaluation_interval: 5s

scrape_configs:
  - job_name: 'prometheus'
    static_configs:
      - targets: ['localhost:9090']

  - job_name: 'api-server'
    static_configs:
      - targets: ['api-server:8080']
    metrics_path: /metrics
""")

# =============================================================================
# 数据库初始化
# =============================================================================
# 创建 API 服务器使用的数据库结构。PostgreSQL 会在首次启动时
# 通过 docker-entrypoint-initdb.d 卷挂载自动执行此脚本。

Path("config/init.sql").write_text("""\
-- SRE 演示的数据库初始化脚本
-- 创建数据表和示例数据

-- 用户表
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    email VARCHAR(255) UNIQUE NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 订单表
CREATE TABLE IF NOT EXISTS orders (
    id SERIAL PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    total DECIMAL(10, 2) NOT NULL,
    status VARCHAR(50) DEFAULT 'pending',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 插入示例用户
INSERT INTO users (name, email) VALUES
    ('Alice Johnson', 'alice@example.com'),
    ('Bob Smith', 'bob@example.com'),
    ('Carol Williams', 'carol@example.com'),
    ('David Brown', 'david@example.com'),
    ('Eva Martinez', 'eva@example.com'),
    ('Frank Garcia', 'frank@example.com'),
    ('Grace Lee', 'grace@example.com'),
    ('Henry Wilson', 'henry@example.com'),
    ('Ivy Chen', 'ivy@example.com'),
    ('Jack Taylor', 'jack@example.com')
ON CONFLICT (email) DO NOTHING;

-- 插入示例订单
INSERT INTO orders (user_id, total, status) VALUES
    (1, 99.99, 'completed'),
    (1, 149.50, 'completed'),
    (2, 75.00, 'pending'),
    (3, 200.00, 'completed'),
    (4, 45.99, 'shipped'),
    (5, 320.00, 'completed'),
    (6, 89.99, 'pending'),
    (7, 175.50, 'completed'),
    (8, 55.00, 'cancelled'),
    (9, 450.00, 'completed'),
    (10, 125.00, 'shipped'),
    (1, 67.50, 'completed'),
    (2, 230.00, 'completed'),
    (3, 95.00, 'pending'),
    (4, 180.00, 'completed');
""")

# Grafana 数据源配置（把 Grafana 指向本地 Prometheus）
Path("config/grafana-datasources.yml").write_text("""\
apiVersion: 1

datasources:
  - name: Prometheus
    type: prometheus
    access: proxy
    url: http://prometheus:9090
    isDefault: true
    editable: true
""")

# =============================================================================
# API 服务器（FastAPI 应用）
# =============================================================================
# 这是我们要弄坏、再修好的服务。关键特征：
#
#   - 使用可配置的连接池（DB_POOL_SIZE）连接 PostgreSQL
#   - 在 /metrics 暴露 Prometheus 指标：
#       * http_requests_total（counter，按状态码和端点统计）
#       * http_request_duration_milliseconds（histogram，p50/p90/p99）
#       * db_connections_active（gauge，当前连接池使用量）
#       * db_pool_size（gauge，配置的连接池大小）
#   - 在负载下把 DB_POOL_SIZE 设为 1 时，连接会立刻耗尽，
#     导致 500 错误、高延迟，以及“连接池耗尽”的日志
#
# 智能体会通过 Prometheus 和容器日志观察到这些症状，
# 追溯到配置，并修正连接池大小。

Path("services/api_server.py").write_text('''\
"""
SRE 机器人演示的 API 服务器

一个 FastAPI 服务，使用可配置的连接池连接 PostgreSQL。
当 DB_POOL_SIZE 设置过低时，会在负载下导致连接池耗尽。
"""

import os
import time
import asyncio
import logging
import random
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import PlainTextResponse
from prometheus_client import (
    Counter, Histogram, Gauge,
    generate_latest, CONTENT_TYPE_LATEST,
)
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool
from sqlalchemy.exc import OperationalError, TimeoutError as SQLAlchemyTimeoutError

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
)
logger = logging.getLogger(__name__)

# 从环境变量读取配置
DB_HOST = os.getenv("DB_HOST", "postgres")
DB_PORT = os.getenv("DB_PORT", "5432")
DB_NAME = os.getenv("DB_NAME", "demo")
DB_USER = os.getenv("DB_USER", "demo")
DB_PASSWORD = os.getenv("DB_PASSWORD", "demo")
DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "20"))
DB_POOL_TIMEOUT = float(os.getenv("DB_POOL_TIMEOUT", "5"))
SERVICE_NAME = os.getenv("SERVICE_NAME", "api-server")

# Prometheus 指标
REQUEST_COUNT = Counter(
    'http_requests_total',
    'HTTP 请求总数',
    ['service', 'method', 'endpoint', 'status']
)

REQUEST_LATENCY = Histogram(
    'http_request_duration_milliseconds',
    'HTTP 请求延迟（毫秒）',
    ['service', 'method', 'endpoint'],
    buckets=[10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000]
)

DB_CONNECTIONS_ACTIVE = Gauge(
    'db_connections_active',
    '当前活跃的数据库连接数',
    ['service']
)

DB_CONNECTIONS_MAX = Gauge(
    'db_connections_max',
    '连接池中的最大数据库连接数',
    ['service']
)

DB_POOL_SIZE_GAUGE = Gauge(
    'db_pool_size',
    '已配置的数据库连接池大小',
    ['service']
)

# 数据库设置
DATABASE_URL = f"postgresql://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"

engine = None
SessionLocal = None

# 用于并发执行同步数据库代码的线程池
executor = ThreadPoolExecutor(max_workers=20)


def init_database():
    """按配置的连接池大小初始化数据库连接。"""
    global engine, SessionLocal

    logger.info(
        f"正在初始化数据库连接池"
        f"，size={DB_POOL_SIZE}，"
        f"timeout={DB_POOL_TIMEOUT}s"
    )

    engine = create_engine(
        DATABASE_URL,
        poolclass=QueuePool,
        pool_size=DB_POOL_SIZE,
        max_overflow=0,  # 超出 pool_size 时不额外建立连接
        pool_timeout=DB_POOL_TIMEOUT,  # 等待获取连接的秒数
        pool_pre_ping=True,  # 使用前先校验连接可用
    )

    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    # 更新指标
    DB_POOL_SIZE_GAUGE.labels(service=SERVICE_NAME).set(DB_POOL_SIZE)
    DB_CONNECTIONS_MAX.labels(service=SERVICE_NAME).set(DB_POOL_SIZE)

    logger.info(f"数据库连接池已初始化：pool_size={DB_POOL_SIZE}，max_overflow=0")


def update_connection_metrics():
    """更新数据库连接的 Prometheus 指标。"""
    if engine:
        pool = engine.pool
        DB_CONNECTIONS_ACTIVE.labels(service=SERVICE_NAME).set(pool.checkedout())


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期处理函数。"""
    # 启动
    logger.info(f"正在启动 {SERVICE_NAME}")
    logger.info(f"DB_POOL_SIZE={DB_POOL_SIZE}")

    # 等待数据库就绪
    max_retries = 30
    for i in range(max_retries):
        try:
            init_database()
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            logger.info("数据库连接成功")
            break
        except Exception as e:
            if i < max_retries - 1:
                logger.warning(f"数据库尚未就绪，1 秒后重试……（{e}）")
                await asyncio.sleep(1)
            else:
                logger.error(
                    f"重试 {max_retries} 次后"
                    f"仍无法连接数据库"
                )
                raise

    yield

    # 关闭
    logger.info("正在关闭")
    if engine:
        engine.dispose()


app = FastAPI(title="SRE 演示 API 服务器", lifespan=lifespan)


def get_db():
    """获取一个数据库会话。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.get("/health")
async def health_check():
    """健康检查端点。"""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {
            "status": "healthy",
            "service": SERVICE_NAME,
            "db_pool_size": DB_POOL_SIZE,
        }
    except Exception as e:
        logger.error(f"健康检查失败：{e}")
        raise HTTPException(status_code=503, detail=f"数据库状态异常：{str(e)}")


@app.get("/metrics")
async def metrics():
    """Prometheus 指标端点。"""
    update_connection_metrics()
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


def _sync_list_users():
    """list_users 的同步数据库操作。"""
    with SessionLocal() as session:
        # 模拟慢查询，以便在 DB_POOL_SIZE 过低时触发连接池耗尽
        session.execute(text("SELECT pg_sleep(0.2)"))
        result = session.execute(text("SELECT id, name, email FROM users LIMIT 100"))
        return [{"id": row[0], "name": row[1], "email": row[2]} for row in result]


@app.get("/api/users")
async def list_users():
    """列出数据库中的所有用户。"""
    start_time = time.time()
    status = "200"

    try:
        # 为贴近真实，偶发随机错误（约 1% 错误率）
        if random.random() < 0.01:
            status = "500"
            raise HTTPException(status_code=500, detail="数据库瞬时错误")

        update_connection_metrics()

        # 在线程池中执行同步数据库代码，以便并发处理请求
        loop = asyncio.get_running_loop()
        users = await loop.run_in_executor(executor, _sync_list_users)

        return {"users": users, "count": len(users)}

    except (OperationalError, SQLAlchemyTimeoutError) as e:
        status = "500"
        error_msg = str(e)

        if "QueuePool limit" in error_msg or "TimeoutError" in error_msg:
            logger.error(f"连接池已耗尽：{error_msg}")
            raise HTTPException(
                status_code=500,
                detail=(
                    "数据库连接池"
                    "已耗尽。QueuePool 上限"
                    f"为 {DB_POOL_SIZE}"
                    "，连接"
                    "等待超时。"
                )
            )
        else:
            logger.error(f"数据库错误：{error_msg}")
            raise HTTPException(status_code=500, detail=f"数据库错误：{error_msg}")

    except Exception as e:
        status = "500"
        logger.error(f"意外错误：{e}")
        raise HTTPException(status_code=500, detail=str(e))

    finally:
        duration_ms = (time.time() - start_time) * 1000
        REQUEST_COUNT.labels(
            service="user-svc", method="GET",
            endpoint="/api/users", status=status,
        ).inc()
        REQUEST_LATENCY.labels(
            service="user-svc", method="GET",
            endpoint="/api/users",
        ).observe(duration_ms)


@app.get("/api/orders")
async def list_orders():
    """列出最近的订单——返回缓存数据，基本保持健康。"""
    start_time = time.time()
    status = "200"

    try:
        # 为贴近真实，偶发随机错误（约 1% 错误率）
        if random.random() < 0.01:
            status = "500"
            raise HTTPException(status_code=500, detail="缓存瞬时错误")

        # 返回模拟/缓存数据——不使用数据库连接池
        orders = [
            {
                "id": i, "user_id": i % 10 + 1,
                "total": round(random.uniform(10, 500), 2),
                "status": "completed",
                "user_name": f"User {i % 10 + 1}",
            }
            for i in range(1, 11)
        ]

        return {"orders": orders, "count": len(orders)}

    except HTTPException:
        raise

    except Exception as e:
        status = "500"
        logger.error(f"订单端点错误：{e}")
        raise HTTPException(status_code=500, detail=str(e))

    finally:
        duration_ms = (time.time() - start_time) * 1000
        REQUEST_COUNT.labels(
            service="payment-svc", method="GET",
            endpoint="/api/orders", status=status,
        ).inc()
        REQUEST_LATENCY.labels(
            service="payment-svc", method="GET",
            endpoint="/api/orders",
        ).observe(duration_ms)


@app.get("/api/stats")
async def get_stats():
    """获取统计数据——返回缓存数据，基本保持健康。"""
    start_time = time.time()
    status = "200"

    try:
        # 为贴近真实，偶发随机错误（约 1% 错误率）
        if random.random() < 0.01:
            status = "500"
            raise HTTPException(status_code=500, detail="Transient cache error")

        # 返回模拟/缓存数据——不使用数据库连接池
        return {
            "users_count": 1000 + random.randint(0, 50),
            "orders_count": 5000 + random.randint(0, 100),
            "total_revenue": round(random.uniform(50000, 55000), 2),
            "db_pool": {
                "size": DB_POOL_SIZE,
                "checked_out": 0,
                "overflow": 0,
            }
        }

    except HTTPException:
        raise

    except Exception as e:
        status = "500"
        logger.error(f"统计端点错误：{e}")
        raise HTTPException(status_code=500, detail=str(e))

    finally:
        duration_ms = (time.time() - start_time) * 1000
        REQUEST_COUNT.labels(
            service="auth-svc", method="GET",
            endpoint="/api/stats", status=status,
        ).inc()
        REQUEST_LATENCY.labels(
            service="auth-svc", method="GET",
            endpoint="/api/stats",
        ).observe(duration_ms)


@app.get("/")
async def root():
    """根端点。"""
    return {
        "service": SERVICE_NAME,
        "endpoints": ["/health", "/metrics", "/api/users", "/api/orders", "/api/stats"],
        "config": {
            "db_pool_size": DB_POOL_SIZE,
            "db_pool_timeout": DB_POOL_TIMEOUT,
        }
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
''')

# =============================================================================
# DOCKERFILE 与依赖
# =============================================================================
# 构建 api-server 容器。只使用一个 Uvicorn worker，使连接池耗尽的问题
# 更加明显（多个 worker 会掩盖该问题）。

Path("services/Dockerfile").write_text("""\
FROM python:3.11-slim

WORKDIR /app

# 安装 curl 以便健康检查使用
RUN apt-get update && apt-get install -y curl && rm -rf /var/lib/apt/lists/*

# 安装依赖
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 复制应用代码
COPY api_server.py .

# 暴露端口
EXPOSE 8080

# 运行应用——单 worker，以演示连接池耗尽
CMD ["uvicorn", "api_server:app", "--host", "0.0.0.0", "--port", "8080"]
""")

# API 服务器的 Python 依赖
Path("services/requirements.txt").write_text("""\
fastapi==0.109.0
uvicorn==0.27.0
sqlalchemy==2.0.25
psycopg2-binary==2.9.9
prometheus-client==0.19.0
""")

# =============================================================================
# 健康服务模拟器
# =============================================================================
# 为 payment-svc 和 auth-svc 暴露假的 Prometheus 指标。
# 这些指标始终报告健康值，从而在事故期间 api-server 开始失败时
# 形成鲜明对比。

Path("scripts/healthy_services.py").write_text('''\
#!/usr/bin/env python3
"""
健康服务指标服务器

为模拟的健康服务（payment-svc、auth-svc）
暴露 Prometheus 格式的指标。
它们与可能发生真实事故的 api-server 形成视觉对比。
"""

from http.server import HTTPServer, BaseHTTPRequestHandler
import random
import time

# 随时间累积的计数器
request_counts = {
    "payment-svc": {"200": 0, "500": 0},
    "auth-svc": {"200": 0, "500": 0},
}

last_update = time.time()


class MetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_response(404)
            self.end_headers()
            return

        global last_update

        # 根据经过的时间更新计数器（大致与流量速率成正比）
        elapsed = time.time() - last_update
        if elapsed > 0.5:  # 每 0.5 秒更新一次
            # 始终是健康的流量
            request_counts["payment-svc"]["200"] += int(elapsed * random.randint(8, 12))
            request_counts["payment-svc"]["500"] += (
                random.randint(0, 1)
                if random.random() > 0.9 else 0
            )
            request_counts["auth-svc"]["200"] += int(elapsed * random.randint(15, 20))
            request_counts["auth-svc"]["500"] += (
                random.randint(0, 1)
                if random.random() > 0.95 else 0
            )
            last_update = time.time()

        # 健康的延迟取值
        payment_latency_p99 = 100 + random.randint(0, 20)
        payment_latency_p50 = 45 + random.randint(0, 15)
        auth_latency_p99 = 85 + random.randint(0, 15)
        auth_latency_p50 = 25 + random.randint(0, 10)

        metrics = f"""# HELP http_requests_total Total number of HTTP requests
# TYPE http_requests_total counter
http_requests_total\
{{service="payment-svc",status="200"}} \
{request_counts["payment-svc"]["200"]}
http_requests_total\
{{service="payment-svc",status="500"}} \
{request_counts["payment-svc"]["500"]}
http_requests_total\
{{service="auth-svc",status="200"}} \
{request_counts["auth-svc"]["200"]}
http_requests_total\
{{service="auth-svc",status="500"}} \
{request_counts["auth-svc"]["500"]}

# HELP http_request_duration_milliseconds HTTP request latency
# TYPE http_request_duration_milliseconds_bucket gauge
http_request_duration_milliseconds_bucket\
{{service="payment-svc",le="100"}} {int(elapsed * 8)}
http_request_duration_milliseconds_bucket\
{{service="payment-svc",le="250"}} {int(elapsed * 10)}
http_request_duration_milliseconds_bucket\
{{service="payment-svc",le="+Inf"}} {int(elapsed * 10)}
http_request_duration_milliseconds_bucket\
{{service="auth-svc",le="100"}} {int(elapsed * 17)}
http_request_duration_milliseconds_bucket\
{{service="auth-svc",le="250"}} {int(elapsed * 18)}
http_request_duration_milliseconds_bucket\
{{service="auth-svc",le="+Inf"}} {int(elapsed * 18)}

# HELP container_cpu_usage_ratio CPU usage ratio by container
# TYPE container_cpu_usage_ratio gauge
container_cpu_usage_ratio\
{{container="payment-svc",namespace="production"}} \
{0.3 + random.uniform(0, 0.1):.3f}
container_cpu_usage_ratio\
{{container="auth-svc",namespace="production"}} \
{0.2 + random.uniform(0, 0.1):.3f}

# HELP container_memory_usage_ratio Memory usage ratio by container
# TYPE container_memory_usage_ratio gauge
container_memory_usage_ratio\
{{container="payment-svc",namespace="production"}} \
{0.4 + random.uniform(0, 0.1):.3f}
container_memory_usage_ratio\
{{container="auth-svc",namespace="production"}} \
{0.35 + random.uniform(0, 0.1):.3f}

# HELP up Service health status
# TYPE up gauge
up{{service="payment-svc"}} 1
up{{service="auth-svc"}} 1
"""

        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(metrics.encode())

    def log_message(self, format, *args):
        pass  # 抑制日志输出


def main():
    port = 8001
    server = HTTPServer(("", port), MetricsHandler)
    print(f"健康服务指标：http://localhost:{port}/metrics")
    server.serve_forever()


if __name__ == "__main__":
    main()
''')

# =============================================================================
# 流量生成器
# =============================================================================
# 向 API 服务器持续发送 HTTP 请求（约 50 请求/秒）。
# 这确保 Prometheus 总能抓到新鲜的指标。
# 当数据库连接池耗尽时，流量生成器的请求会开始失败，
# 这在 Prometheus 中会表现为错误率升高。

Path("scripts/traffic_generator.py").write_text('''\
#!/usr/bin/env python3
"""
SRE 演示的流量生成器

向 API 服务器持续发送 HTTP 请求，以建立基线负载。
当 DB_POOL_SIZE 过低时，这是触发连接池耗尽所必需的。
"""

import asyncio
import aiohttp
import random
import logging
import os
import signal
import sys
from datetime import datetime

# 配置
API_HOST = os.getenv("API_HOST", "api-server")
API_PORT = os.getenv("API_PORT", "8080")
REQUESTS_PER_SECOND = int(os.getenv("REQUESTS_PER_SECOND", "20"))

BASE_URL = f"http://{API_HOST}:{API_PORT}"
ENDPOINTS = ["/api/users", "/api/orders", "/api/stats"]

# 日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# 统计信息
stats = {
    "total_requests": 0,
    "successful": 0,
    "failed": 0,
    "start_time": None
}

running = True


def signal_handler(sig, frame):
    global running
    logger.info("正在关闭流量生成器……")
    running = False


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


async def make_request(session: aiohttp.ClientSession, endpoint: str):
    """向 API 服务器发起一次 HTTP 请求。"""
    url = f"{BASE_URL}{endpoint}"
    stats["total_requests"] += 1

    try:
        async with session.get(
            url, timeout=aiohttp.ClientTimeout(total=30),
        ) as response:
            if response.status == 200:
                stats["successful"] += 1
            else:
                stats["failed"] += 1
                if stats["failed"] % 10 == 1:  # 每 10 次失败记录一次日志
                    logger.warning(f"请求失败：{endpoint} -> {response.status}")
    except asyncio.TimeoutError:
        stats["failed"] += 1
        logger.warning(f"请求超时：{endpoint}")
    except aiohttp.ClientError as e:
        stats["failed"] += 1
        if stats["failed"] % 10 == 1:
            logger.warning(f"请求出错：{endpoint} -> {e}")
    except Exception as e:
        stats["failed"] += 1
        logger.error(f"意外错误：{endpoint} -> {e}")


async def print_stats():
    """定期打印统计信息。"""
    while running:
        await asyncio.sleep(10)
        if stats["start_time"]:
            elapsed = (datetime.now() - stats["start_time"]).total_seconds()
            rps = stats["total_requests"] / elapsed if elapsed > 0 else 0
            success_rate = (
                (stats["successful"]
                 / stats["total_requests"] * 100)
                if stats["total_requests"] > 0
                else 0
            )

            logger.info(
                f"统计：共 {stats['total_requests']} 次请求，"
                f"成功 {stats['successful']} 次，失败 {stats['failed']} 次，"
                f"{rps:.1f} 请求/秒，成功率 {success_rate:.1f}%"
            )


async def wait_for_api():
    """等待 API 服务器就绪。"""
    logger.info(f"正在等待 API 服务器就绪：{BASE_URL}……")

    async with aiohttp.ClientSession() as session:
        for i in range(60):  # 最多等待 60 秒
            try:
                async with session.get(
                    f"{BASE_URL}/health",
                    timeout=aiohttp.ClientTimeout(total=5),
                ) as response:
                    if response.status == 200:
                        logger.info("API 服务器已就绪！")
                        return True
            except Exception:
                pass

            await asyncio.sleep(1)
            if i % 5 == 0:
                logger.info(f"仍在等待 API 服务器……（{i}s）")

    logger.error("API 服务器未能及时就绪")
    return False


async def generate_traffic():
    """流量生成的主循环。"""
    global running

    if not await wait_for_api():
        return

    stats["start_time"] = datetime.now()
    delay = 1.0 / REQUESTS_PER_SECOND

    logger.info(f"开始生成流量：每秒 {REQUESTS_PER_SECOND} 个请求")

    # 启动统计信息打印任务
    stats_task = asyncio.create_task(print_stats())

    async with aiohttp.ClientSession() as session:
        while running:
            endpoint = random.choice(ENDPOINTS)
            asyncio.create_task(make_request(session, endpoint))
            await asyncio.sleep(delay)

    stats_task.cancel()

    # 最终统计
    elapsed = (datetime.now() - stats["start_time"]).total_seconds()
    logger.info(f"最终统计：{elapsed:.1f} 秒内共 {stats['total_requests']} 次请求")
    logger.info(f"成功：{stats['successful']} 次，失败：{stats['failed']} 次")


if __name__ == "__main__":
    logger.info("流量生成器正在启动……")
    logger.info(f"目标地址：{BASE_URL}")
    logger.info(f"速率：每秒 {REQUESTS_PER_SECOND} 个请求")

    try:
        asyncio.run(generate_traffic())
    except KeyboardInterrupt:
        logger.info("流量生成器已停止")
''')

# =============================================================================
# 安全钩子
# =============================================================================
# 在执行智能体写操作之前对其进行校验的 shell 脚本。
# Claude Agent SDK 把它们作为 PreToolUse 钩子运行——如果某个钩子以
# 非零状态退出，该工具调用就会被阻止。
#
#   validate_pool_size.sh：
#     确保 DB_POOL_SIZE 的改动量保持在 5–100 之内（安全运行区间）。
#     在 edit_config_file 调用之前触发。
#
#   validate_config_before_deploy.sh：
#     在允许执行部署命令之前检查配置取值是否合理。
#     在重新部署 api-server 的 run_shell_command 调用之前触发。

Path("hooks/validate_pool_size.sh").write_text("""\
#!/bin/bash
# 校验 DB_POOL_SIZE 的改动是否保持在安全运行区间内。
INPUT=$(cat)

NEW_VALUE=$(echo "$INPUT" | python3 -c "
import sys, json
data = json.load(sys.stdin)
inp = data.get('input', {})
replace_val = inp.get('new_value', '') or inp.get('replace', '')
for part in replace_val.split('\\n'):
    if 'DB_POOL_SIZE' in part:
        val = part.split('=')[1].strip()
        print(val)
        break
" 2>/dev/null)

if [ -n "$NEW_VALUE" ]; then
    if [ "$NEW_VALUE" -lt 5 ] 2>/dev/null || [ "$NEW_VALUE" -gt 100 ] 2>/dev/null; then
        echo "BLOCKED: DB_POOL_SIZE=$NEW_VALUE 超出安全范围（5-100）"
        exit 1
    fi
fi
exit 0
""")

Path("hooks/validate_config_before_deploy.sh").write_text("""\
#!/bin/bash
# 在允许执行部署命令之前，校验配置取值是否合理。
INPUT=$(cat)

COMMAND=$(echo "$INPUT" | python3 -c "
import sys, json
data = json.load(sys.stdin)
print(data.get('input', {}).get('command', ''))
" 2>/dev/null)

if echo "$COMMAND" | grep -q "up.*api-server"; then
    CONFIG_FILE="config/api-server.env"
    if [ -f "$CONFIG_FILE" ]; then
        POOL_SIZE=$(grep DB_POOL_SIZE "$CONFIG_FILE" | cut -d= -f2)
        if [ -n "$POOL_SIZE" ] && \
           { [ "$POOL_SIZE" -lt 5 ] 2>/dev/null || \
             [ "$POOL_SIZE" -gt 100 ] 2>/dev/null; }; then
            echo "BLOCKED: DB_POOL_SIZE=$POOL_SIZE 超出安全范围，无法部署（安全范围：5-100）"
            exit 1
        fi
    fi
fi
exit 0
""")

for hook_file in [
    "hooks/validate_pool_size.sh",
    "hooks/validate_config_before_deploy.sh",
]:
    p = Path(hook_file)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)

print("基础设施文件已成功生成。")
print()
print("  已创建目录：config/, services/, scripts/, hooks/, postmortems/")
print("  Docker Compose：     config/docker-compose.yml")
print("  Prometheus 配置：    config/prometheus.yml")
print("  API 服务器：         services/api_server.py")
print("  流量生成器：         scripts/traffic_generator.py")
print(
    "  安全钩子：           hooks/validate_pool_size.sh、"
    "hooks/validate_config_before_deploy.sh"
)
