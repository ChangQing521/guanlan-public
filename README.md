<div align="center">
  <img src="frontend/public/assets/guanlan-lockup.png" alt="观澜" width="420">
  <h1>观澜 · K 线训练与复盘终端</h1>
  <p>把下一根 K 线，留给自己。</p>
  <p>在历史行情中逐根回放，先记下判断，再模拟下单。训练结束后，回到当时的图表检查每一次决策。</p>
  <p>
    <img alt="React 19" src="https://img.shields.io/badge/React-19-0C617C?style=flat-square&amp;logo=react&amp;logoColor=white">
    <img alt="TypeScript" src="https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&amp;logo=typescript&amp;logoColor=white">
    <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-007D72?style=flat-square&amp;logo=fastapi&amp;logoColor=white">
    <img alt="SQLite" src="https://img.shields.io/badge/SQLite-064B72?style=flat-square&amp;logo=sqlite&amp;logoColor=white">
    <img alt="Docker Compose" src="https://img.shields.io/badge/Docker-Compose-1769B7?style=flat-square&amp;logo=docker&amp;logoColor=white">
  </p>
</div>

<p align="center">
  <a href="docs/screenshots/workbench.png"><img src="docs/screenshots/workbench.png" alt="训练工作台，逐根回放 K 线并进行模拟下单" width="100%"></a>
</p>

<p align="center">
  <a href="docs/screenshots/lobby.png"><img src="docs/screenshots/lobby.png" alt="训练大厅，选择品种和训练起点" width="32%"></a>
  <a href="docs/screenshots/market.png"><img src="docs/screenshots/market.png" alt="行情数据管理，导入历史行情并检查数据缺口" width="32%"></a>
  <a href="docs/screenshots/review.png"><img src="docs/screenshots/review.png" alt="训练数据中心，查看净值曲线和交易明细" width="32%"></a>
</p>

<p align="center"><em>工作台按进度展示行情。下方依次是训练大厅、行情数据管理和训练复盘。</em></p>

## 一局训练怎么进行

1. **准备行情**　在「行情数据管理」同步历史 K 线或导入黄金 CSV，先检查时间缺口和异常数据。
2. **选择起点**　在「训练大厅」指定品种或让系统随机选择。工作台隐藏后续行情，可以逐根推进，也可以定速播放。
3. **记录判断**　用趋势线、矩形和盈亏比工具标记位置，写下入场理由和风险点，再设置模拟仓位、止损和止盈。
4. **回看执行**　结束后打开「训练数据中心」，对照交易快照、笔记和净值曲线，检查当时的判断与实际操作是否一致。

订单只在本地模拟执行。训练引擎计算手续费、点差和滑点，复盘报告包含胜率、最大回撤、盈亏比及持仓时长。

## 用 Docker Compose 启动

安装带 Compose 插件的 Docker，然后克隆仓库并启动服务。

```bash
git clone https://github.com/ChangQing521/guanlan.git
cd guanlan
docker compose up -d --build
docker compose ps
```

打开 [观澜](http://127.0.0.1:3333)，也可以单独查看 [API 健康状态](http://127.0.0.1:8899/api/health)。首次启动会初始化数据库和品种配置，训练所需的历史行情需要自行同步或导入。

| 项目 | 默认设置 |
| --- | --- |
| 网页 | 本机端口 `3333`，可用 `WEB_BIND_PORT` 调整 |
| API | 本机端口 `8899`，可用 `API_BIND_PORT` 调整 |
| 本地数据 | 仓库根目录的 `data/` 挂载到 API 容器的 `/data` |

如果端口已占用，在根目录的本地 `.env` 中设置新端口，再运行 `docker compose up -d`。默认仅对本机开放。请勿提交本地配置、训练记录和备份。

### 行情同步的网络设置

行情同步默认尝试使用本机代理。容器中的回环地址指向容器自身。如果网络允许直接访问行情接口，在仓库根目录新建本地 `docker-compose.override.yml`，通过以下配置关闭应用内代理。

```yaml
services:
  api:
    environment:
      KLINE_HTTP_PROXY: ""
```

重新运行 `docker compose up -d` 使配置生效。如需使用代理，请把空字符串改为 API 容器可访问的代理地址。黄金 CSV 可以直接从本地导入。

## 准备历史数据

**永续合约行情**　通过 Binance Futures 公共接口按品种、周期和时间范围同步，例如 BTCUSDT 或 ETHUSDT。后台任务支持查看进度、取消和检查数据缺口。若希望切换多个周期，可以先同步连续的 1 分钟数据，让系统在本地聚合。

**黄金行情**　导入 XAUUSD 的 1 分钟 UTF-8 CSV。时间列可以用 `timestamp`、`time`、`date` 或 `datetime`，价格列必须包含开、高、低、收，成交量可省略。建议使用带时区的 ISO 8601 时间。表头示例如下。

```csv
timestamp,open,high,low,close,volume
```

支持 `1m`、`5m`、`15m`、`1h`、`4h`、`1d` 六个周期。训练大厅默认从 4 小时周期开始，至少需要 60 根可用的 4 小时 K 线。若提示数据不足，请扩大同步范围，并检查聚合后的数据量。已有交易记录的训练局会锁定周期，建议在首笔模拟下单前选好分析周期。

## 本地开发

建议使用 Python 3.12 和 Node.js 22。创建并激活 Python 虚拟环境后，在一个终端从仓库根目录启动后端。

```bash
cd backend
python -m pip install -r requirements.txt -r requirements-dev.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8899 --reload
```

在另一个终端从仓库根目录启动前端。

```bash
cd frontend
npm ci
npm run dev -- --host 127.0.0.1
```

打开 [本地开发页面](http://127.0.0.1:3410)。Vite 将 `/api` 请求转发到本机后端。可以在 `backend/` 中运行 `python -m pytest tests`，在 `frontend/` 中运行 `npm run build`。

## 代码导航

| 路径 | 内容 |
| --- | --- |
| [backend/app/services/engine.py](backend/app/services/engine.py) | 训练起点、行情推进、模拟订单和报告 |
| [backend/app/services/market_data.py](backend/app/services/market_data.py) | 行情同步、CSV 导入与周期聚合 |
| [backend/app/services/jobs.py](backend/app/services/jobs.py) | 后台任务、进度记录和异常任务回收 |
| [backend/tests](backend/tests) | 交易、行情、任务和备份测试 |
| [frontend/src/pages](frontend/src/pages) | 训练大厅、工作台、日历、复盘与设置 |
| [frontend/src/features/chart](frontend/src/features/chart) | K 线图与净值曲线 |

停止容器可运行 `docker compose down`。本地数据保存在挂载目录中，升级或恢复数据前建议先在应用内创建备份。
