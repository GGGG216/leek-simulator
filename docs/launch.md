# 在本机启动

先将项目解压到可写目录。需要 [Python 3.10 或更新版本](https://www.python.org/downloads/)。要使用 DeepSeek Harness，请先准备 [Node.js 24.9 或更新版本](https://nodejs.org/) 和 npm。

| 平台 | 正常启动 | 直接进入规则模式 |
| --- | --- | --- |
| Windows | 双击 `start.bat` | PowerShell 中执行 `.\start.bat --rules` |
| macOS | 双击 `start.command` | 在终端执行 `sh start.sh --rules` |
| Linux | 在终端执行 `sh start.sh` | 在终端执行 `sh start.sh --rules` |

正常启动后浏览器会打开 [127.0.0.1:8765](http://127.0.0.1:8765/)。首次启动时若终端提示输入密钥，输入内容不会回显。直接回车可进入规则模式。关闭网页后服务仍在运行，回到终端按 Ctrl+C 停止。端口占用时可加 `--port 8766`，使用 `--no-open` 可关闭自动打开浏览器。

### Windows 持续监控

1. 更新前回到原启动窗口按 Ctrl+C，等待进程退出，按[升级说明](recovery.md#v07-升级和备份)备份。保留原 `data` 目录。下载 ZIP 的用户请确认双击的是新版本的 `start.bat`。
2. 程序启动后，先检查右上角行情状态。点击铃铛可看全部未读重大信号。点击齿轮或进入 **信号中心 → 微信提醒**，按[图解](serverchan.md)设置个人微信。
3. 关闭浏览器、锁定屏幕或最小化窗口都可以。请保持电脑唤醒、联网并保留启动窗口。休眠、关机、退出终端或 Windows 更新重启会中断监控。重启电脑后需再双击 `start.bat`，程序不会自行安装开机任务。
4. 在 PowerShell 使用 `.\start.bat --no-open` 可不自动打开网页。要用规则模拟，可执行 `.\start.bat --rules`。规则推演共振需单独开启通知。只读查看用 `.\start.bat --offline`，此时不会联网发送或保存设置。

端口变化不影响原有数据。使用 `--data` 时要保持同一路径，否则新目录会有独立的账户、提醒配置和队列。

### 断网与检查历史

日常启动遇到行情中断时会自动暂停和重试。重启时请继续使用相同数据目录，首次取得有效行情后恢复模拟。只读查看时使用 `--offline`，此模式不自动联网。参见[中断恢复、离线查看和备份](recovery.md)。

## 第一次运行会安装什么

- 启动器先检查纽约与香港的时区数据。如系统缺少时区库，启动器用 pip 将 `tzdata` 安装到项目的 `.runtime/python`。安装失败时请检查 Python 自带的 pip 和网络。也可在项目目录执行 `python -m pip install --target .runtime/python tzdata`。
- 正常模式优先复用项目内或系统中版本匹配的 `dsh`。未找到兼容版本时，启动器用 npm 将 [@deepseek-ai/dsh 0.2.2-rc.5](https://www.npmjs.com/package/@deepseek-ai/dsh/v/0.2.2-rc.5) 安装到 `.runtime`。Linux 实测含缓存约占 1.5 GiB，其他平台可能不同。网络较慢时可先使用 `--rules`。
- 缺少 Node.js、版本过低或 Harness 安装失败时，终端会提示原因，本次自动使用规则模式。规则模式跳过 Harness 安装及模型调用，仍联网获取行情与资讯。
- 依赖安装和版本检查使用独立的临时配置目录。启动器不要求输入密钥，后续认证由模拟器处理。

## 命令行

在项目目录执行 `python bootstrap.py --help` 查看参数。若系统将 Python 命令命名为 `python3` 或 `py -3`，请相应替换。三个启动脚本都会将参数传给 `run.py`，相对路径按项目目录解释。

```sh
python bootstrap.py --rules --port 8766 --no-open
python bootstrap.py --offline
python bootstrap.py --replay --offline
```

离线回放需要本地已保存的回放快照。启动器收到 `--offline` 后会跳过所有联网安装。`--help` 也不会安装依赖。

可用 `python -m unittest tests.test_bootstrap -v` 验证启动参数、依赖版本判断及降级行为。POSIX 脚本测试覆盖了包含空格的目录和中文参数。Windows 批处理脚本需要在 Windows 上运行。
