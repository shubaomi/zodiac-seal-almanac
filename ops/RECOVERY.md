# 发布和恢复

## 仅构建产物发布

只使用含本节功能且与已审提交逐字节核对过的 deploy.sh 和 ops。旧脚本可能忽略参数并触发完整发布。无参数仍为完整部署。只发布 UI 时先在同版工具目录执行下面的静态检查，确认 SSH 目标、产物来源和上一个实际运行版本。不要用 Git HEAD 代替生产证据。

```bash
grep -Fq 'exec python3 -IB "$hr_ops/build_only.py"' ./deploy.sh || exit 1
# SHA 是审核过的界面提交的完整 40 位哈希
./deploy.sh --build-only prepare "$SHA"
python3 -IB ops/test_build_only.py "$SHA"
./deploy.sh --build-only preview "$SHA"
./deploy.sh --build-only publish "$SHA"
./deploy.sh --build-only check "$SHA"
```

只从已有仓库读取目标提交的 zodiac-seal-almanac.html，核对内容与大小。以原子交换保留上一份单文件，不修改 start.sh、反向代理或进程。验收涵盖 12 时辰、子时跨日、印章与窄屏。

- 准备前比对本次改动与已运行版本，检查依赖和回滚点。工具只允许首次已知版本或在本机登记的成功版本。完整发布后必须重新校准基线。每个 SHA 对应一个独立回执，保留现有版本，禁止覆盖回执或复用过期归档。
- 在服务器 Linux 上执行，需 Python 3.12、同盘 renameat2、已验证的服务管理器和同版运行环境。保留 3456 MiB 以上可用空间再切换。与完整发布共用独占锁。测试用临时副本、回环 HTTP 和独立进程代替生产服务，拒绝确认、恢复、回退、缺空间和配置变化均须通过。
- 预览通过 SSH 转发本机 31984 到服务器 127.0.0.1:31984。在装有 Python Playwright 和 Chrome 的工作站执行 `python -IB ops/verify_ui.py http://127.0.0.1:31984/ VERSION`。发布出现 VERIFY 时用 `python -IB ops/verify_ui.py https://shengxiao.hihongrun.com/ VERSION`。VERSION 使用本次命令打印的版本。两次都只在测试成功时于 240 秒内回传一行 `ACCEPT VERSION`。不确认则预览不放行或发布自动换回。严禁复用真实用户浏览器资料。
- 主动回滚用 `./deploy.sh --build-only rollback "$SHA"`。异常中断先核对 /var/lib/hongrun-recovery-v5/zodiac-seal-almanac/ui-pending 和 ui-提交号/receipt.json，确认对应操作后运行 `./deploy.sh --build-only recover "$SHA"`。再跑 check 并核对公网旧页面。校验不符时保留现场，不重置配置、不回写数据、不用全量部署解锁。
- 校验配置摘要、实际进程环境、依赖和双份产物，排除运行缓存。不得上传配置文件。数据库业务数据与用户媒体不属于构建产物，也不参与回退。

## 完整发布与恢复

继续使用本项目原来的部署命令及参数。部署入口、ops 目录下的验收与恢复工具需同版更新。以下命令在生产源码根目录执行，前两条用于查询，后两条会改变运行状态，须先取得对应操作授权。

```sh
python3 -IB ops/recovery.py inventory
python3 -IB ops/recovery.py check
python3 -IB ops/recovery.py rollback TRANSACTION_ID
python3 -IB ops/recovery.py recover TRANSACTION_ID
```

- inventory 列出已登记的历史入口及本机恢复批次。check 验证在线服务和已有恢复材料。没有本工具生成的上一版时只核验当前版本，不会把任意历史目录认作可回退版本。
- rollback 用上一成功批次的 ID 恢复该次切换前的应用；recover 用未决批次 ID 处理异常中断。未决批次不得跳过检查或手工冒充成功。先核对当前版本、待恢复内容、依赖链接、可用空间和数据库兼容性。手动回退失败时尝试恢复现场。停电、强制杀进程、外部依赖丢失或服务启动失败可能需要人工处理。
- 运行材料和项目独占状态保存在服务器私有目录 /var/lib/hongrun-recovery-v5/zodiac-seal-almanac/，仅管理员可访问。保留当前应用依赖的源目录、模型树、私有配置和数据库备份。快照可能包含项目运行配置，不得上传或公开。外部链接按目标校验，不能只留链接或将私有文件复制到公开目录。
- 公开验收成功才允许清理已登记的历史构建或缓存。版本式发布保护最近三个不同的已登记验收版本、直接前版及已识别的依赖，快照式项目保留最近一次成功发布前的恢复材料。失败、未完成或外部链接不明时先检查，勿自行删除。RELEASE_RETENTION=off 和 dry-run 仍执行应用发布，不能用于只读巡检。
- 回退应用不反向执行数据库迁移或更改签名密钥。已有服务的跨版本数据库兼容性须单独核实。定时任务只恢复本项目管理的区段。不得用整机 crontab 或 PM2 全局快照覆盖其他项目。
