# ScriptTask

ScriptTask 是一个轻量的 Python 任务调度台。它只用 Python 标准库，不需要授权码，用来定时运行脚本、管理项目目录和虚拟环境，也能把多段脚本连成流程。

同一套程序有三种用法：用 Docker 放到服务器上，在本机用 Python 直接跑，或者在 Windows 上安装成桌面程序。界面是中文的。

默认账号 `admin`，默认密码 `admin123`。第一次登录后请到「用户」里修改。

## 它能做什么

- 按手动、间隔、指定时间或 Cron 运行任务。Cron 用选择器填写，不用手写表达式。
- 把脚本放进项目，给每个项目单独的 Python 环境。环境里可以在线安装插件，也可以用离线包安装。
- 把多个步骤连成流程，按成功或失败往下走。
- 总览里查看今天的执行、近 7 日成败、本机资源，以及每个任务的成功和失败次数。
- 执行记录、日志、文件库、环境变量、通知、用户权限和简单的中文助手。
- 可以把任务分到其他电脑上的代理节点。

任务、项目和日志保存在本机的 `data` 目录，不上传到别处。

## Docker 部署

需要本机已经安装 Docker。在项目目录执行：

```bash
docker compose up -d --build
```

浏览器打开 `http://服务器地址:8731`。数据在名为 `scripttask-data` 的卷里，重建容器不会清掉任务。

停止：

```bash
docker compose down
```

只映射到本机时，把 `docker-compose.yml` 里的端口改成 `127.0.0.1:8731:8731`。

## 本地部署

需要 Python 3.11 或更高版本。这个程序没有第三方依赖。

```bash
python3 run.py --host 0.0.0.0 --port 8731 --no-window
```

Windows 上如果只要自己用，可以打开窗口：

```bat
py -3 run.py
```

浏览器访问 `http://127.0.0.1:8731`。从源码运行时，数据在项目下的 `data` 目录。按 Ctrl+C 停止。在界面里点「设置 → 退出程序」也会停掉调度。

## Windows 桌面安装

桌面版安装后，数据和程序都在 `%LOCALAPPDATA%\ScriptTask`。关掉浏览器窗口时调度还在后台，再次打开桌面图标即可回到界面。要彻底退出，打开「设置」，点「退出程序」。

从 [Releases](https://github.com/carychen0918/ScriptTask/releases) 下载 `ScriptTask-Setup.exe`，双击安装。安装完成会在桌面生成 ScriptTask 图标并自动打开。

也可以自己打包：

```bat
py -3 -m pip install pyinstaller
py -3 -m PyInstaller ScriptTask.spec --noconfirm
```

打包结果在 `dist\ScriptTask\ScriptTask.exe`，双击即可运行，效果和安装版相同。

## 页面参考
<img width="2559" height="1271" alt="image" src="https://github.com/user-attachments/assets/c744d8c6-5fd3-4c7a-ac19-c1f700b58b67" />
创建环境
<img width="2559" height="1271" alt="image" src="https://github.com/user-attachments/assets/6b9fd1b1-5bb5-4e09-aab4-9e5f8d70c361" />
创建项目
<img width="2559" height="1271" alt="image" src="https://github.com/user-attachments/assets/bfe878c6-9472-4cdf-a212-50ecbe7bf826" />
创建任务
<img width="2559" height="1271" alt="image" src="https://github.com/user-attachments/assets/982cefae-a96a-4b73-8645-2aacc86edc5b" />
运行任务
<img width="2559" height="1271" alt="image" src="https://github.com/user-attachments/assets/c3ac8333-a816-4579-9fdd-86b37b26d88c" />
变量管理
<img width="2559" height="1271" alt="image" src="https://github.com/user-attachments/assets/ac16a0c1-7470-44d9-8a16-2605a36ffa56" />
通知配置
<img width="2559" height="1271" alt="image" src="https://github.com/user-attachments/assets/710e4e24-5041-4723-8942-eda4fc1936c3" />
本地化用户配置
<img width="2559" height="1271" alt="image" src="https://github.com/user-attachments/assets/d5705aaa-03ce-4d46-9063-c7bca2a77543" />
桌面应用
<img width="1898" height="1248" alt="image" src="https://github.com/user-attachments/assets/cbe9d904-250f-4a01-af00-5270c44def86" />
<img width="1898" height="1248" alt="image" src="https://github.com/user-attachments/assets/000a263e-7d29-443b-8d06-cc14bddf06aa" />

## 许可

本项目以 [MIT](LICENSE) 协议开源，可以自由使用、修改和再分发。
