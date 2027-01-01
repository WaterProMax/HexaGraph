# 折光群岛｜原创光路解谜 Web 游戏

> 一款基于纯逻辑光路引擎的原创解谜游戏，玩家通过旋转镜面引导光线点亮晶石与灯塔。

## 🌊 游戏特色

- **纯逻辑光路引擎**：精确模拟光线反射、分光、滤片、礁石阻挡等物理行为
- **12个原创关卡**：三片海域（海洋、珊瑚海、深海）各4关，棋盘尺寸5×5至8×8
- **深度解谜体验**：从基础反射教学到复杂分光汇合、环路控制、单向滤片挑战
- **精美视觉表现**：深靛海面、青绿小岛、铜制镜架、菲涅尔灯塔与晶石的SVG分层绘制
- **无障碍设计**：全程静音，光脉冲与粒子反馈，键盘操作支持（方向键、空格、Z/R/Esc）

## 🎯 核心玩法

- **光源**：固定位置发射单向光线（上/下/左/右）
- **镜面**：斜镜（`/`）与反斜镜（`\`）实现四向反射
- **分光器**：保留直射并按镜向反射一支光线
- **方向滤片**：只允许指定方向光线通过，每点顺时针转90°
- **礁石**：完全阻挡光线
- **晶石**：透光并点亮
- **灯塔**：吸收光线并点亮
- **通关条件**：所有晶石和灯塔在同一时刻亮起

## ⚙️ 技术架构

- **前端**：原生 HTML/CSS/JavaScript + Canvas/SVG 渲染
- **后端**：单进程 Node.js 标准库服务
- **数据存储**：本地 JSON 文件原子替换
- **测试框架**：Node.js 内置 `node:test` 测试套件

## 🚀 快速开始

### 环境要求
- Node.js v18.0+
- 无需额外依赖或构建工具

### 安装与运行
```bash
# 克隆仓库
git clone https://github.com/WaterProMax/HexaGraph.git
cd HexaGraph/docs/evidence/delivery-cases/prism/app

# 启动开发服务器
npm start
# 或
npm run dev
```

默认监听 `http://127.0.0.1:3000`

### 自定义端口
```bash
PORT=8080 npm start
```

## 🧪 测试验证

### 运行质量测试
```bash
node --test tests/quality.test.js
```

### 运行交付契约测试
```bash
node --test tests/delivery.test.js
```

### 运行全部测试
```bash
node --test --test-concurrency=1 tests/*.test.js
```

## 📋 功能清单

| 功能 | 状态 | 描述 |
|------|------|------|
| **F1 纯逻辑光路引擎** | ✅ | 四向反射、分光汇合、环路终止、礁石挡光、晶石点亮、灯塔吸收 |
| **F2 12个原创关卡** | ✅ | 三海域各4关，5×5至8×8棋盘，最短步数验证 |
| **F3 操作流程** | ✅ | 点击/触屏/键盘操作、撤销(Z)、重开(R)、暂停(Esc)、提示 |
| **F4 服务端存档** | ✅ | GET/PUT/POST API、防伪造校验、单机单存档 |
| **F5 质量保障** | ✅ | 四向反射、分光汇合、环路、撤销一致性、全关最优、伪造、重启恢复 |
| **F6 第一关契约** | ✅ | 坐标从1开始，先行后列，5×5棋盘，光源(3,1)向右 |
| **F7 画面表现** | ✅ | 深靛海面、青绿小岛、正交视角、三海域配色 |
| **F8 交付契约** | ✅ | 单进程Node.js、健康检查、静态目录、错误处理 |

## 📁 项目结构

```
├── package.json          # 项目配置
├── server.js             # 服务端入口
├── public/               # 静态资源
│   ├── index.html        # 主页面
│   ├── app.js            # 应用逻辑
│   └── render.js         # 渲染逻辑
├── src/                  # 模块化源码
│   ├── engine.js         # 光路计算引擎 (M1)
│   ├── levels.js         # 关卡数据 (M2)
│   ├── stars.js          # 星级计算 (M2)
│   ├── session.js        # 游戏会话 (M3)
│   └── store.js          # 数据存储 (M4)
├── tests/                # 测试套件
│   ├── quality.test.js   # 质量保障测试 (T-06)
│   ├── delivery.test.js  # 交付契约测试 (T-06)
│   ├── engine.test.js    # 光路引擎测试 (T-01)
│   ├── levels.test.js    # 关卡数据测试 (T-02)
│   ├── session.test.js   # 会话管理测试 (T-03)
│   ├── server.test.js    # 服务端测试 (T-01)
│   └── ui.test.js        # UI交互测试 (T-04)
└── data/                 # 运行时存档数据
```

## 📜 许可证

MIT License

Copyright (c) 2024 折光群岛开发团队

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
