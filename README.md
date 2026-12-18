# wintools

WorkBuddy 在本地生成的 Windows 工具归档，便于换机、重装或日后继续使用时快速找回。

## 目录索引

| 路径 | 项目 | 形态 | 快速使用 |
| --- | --- | --- | --- |
| `wb-browser-proxy-win/` | Windows 浏览器代理开关 | Python + 批处理 | 见下文 |

## wb-browser-proxy-win

- 主程序 `wb-proxy-win.py`，说明见项目内 `README.md`
- 批处理脚本为安装 / 启动 / 停止 / 卸载入口：`install.bat`、`start.bat`、`stop.bat`、`uninstall.bat`
- 已排除：`dist/`、`__pycache__/` 与测试运行产物

## 备注

- 归档日期：2026-12-18
- 脚本中的本机路径等信息按需自行调整
