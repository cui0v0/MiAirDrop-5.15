# GitHub 推送与发包流程（给后续 AI / 维护者）

本文给后续接手的人或 AI 模型使用，避免每次都猜测“应该操作哪一层目录”、版本怎么打、Release 怎么发。

## 1. 认准唯一正确的 Git 仓库目录

**唯一应该 commit / push 的目录：**

```text
/Users/cui0v0/Documents/编程/MiAirDrop-5.15/miairdrop-5.15
```

它本身就是一个独立 Git 仓库：

- `git rev-parse --show-toplevel` 必须输出 `.../MiAirDrop-5.15/miairdrop-5.15`
- `origin`：`https://github.com/cui0v0/MiAirDrop-5.15.git`
- 发布分支：`main`
- 历史提交/标签：`2026.12.25.1`、`2026.12.28.2`、`2026.12.29.3`

**不要在上层目录操作 Git：**

```text
/Users/cui0v0/Documents/编程/MiAirDrop-5.15
```

上层目录也有一个 `.git`（历史上误建的本地 `master` 空分支，暂存过 497 个文件，包含 `MiAirDrop-2026.12.21.8/`、`miairdrop-blobs/`、`ref-*` 等大参考资料），它**不是**发布仓库，**不要在上层 commit 或 push**。下面的同级目录都属于参考资料/构建输入，不属于发布仓库：

- `miairdrop-blobs/`、`miairdrop-abi/`、`miairdrop-driver/`
- `ref-KernelSU/`、`ref-Xiaomi-fuxi/`、`ref-houji-airdrop/`、`ref-s23-ultra-tweaks/`
- `upstream-MiAirDrop-6.6/`、`upstream-wxx-MiAirDrop/`
- `qcacld-3.0/`、`qca-wifi-host-cmn/`
- `MiAirDrop-2026.12.21.8/`（旧测试包）
- 内层仓库的 `out/`、`*.zip`、`*.ko`、`.DS_Store` 也已被忽略或不提交

检查方法：

```sh
cd /Users/cui0v0/Documents/编程/MiAirDrop-5.15/miairdrop-5.15
git rev-parse --show-toplevel
git remote -v
git status --short
```

## 2. 同步远端 `main`（重要）

内层仓库的本地 `main` 可能落后于 `origin/main`（例如 `2026.12.28.2` 曾通过上层仓库推送，内层 `main` 还停在 `2026.12.25.1`）。发布前必须先同步，否则新提交无法 fast-forward：

```sh
git fetch origin
git rev-parse --short HEAD origin/main
git rev-list --left-right --count HEAD...origin/main
```

若发现本地落后但工作区已有未提交的新改动：

```sh
# 工作区文件已经包含最新代码时，用 mixed reset 把分支/索引对齐远端，
# 不覆盖工作树文件；执行前先确认 git diff origin/main 只有预期改动
git reset --mixed origin/main
git diff origin/main --stat
```

如果本地有独立提交需要保留，则用 rebase 而不是 mixed reset：

```sh
git rebase origin/main
```

发布前确认 `git status` 中**没有**出现参考目录、旧包、`.DS_Store` 或 `out/`。

## 3. 版本号与文档

版本格式 `YYYY.MM.DD.N`（当日递增）。需要同步修改：

- `tools/build.py` 的 `MODULE_VERSION`
- `README.md`（产物表、安装命令、版本说明）
- `RELEASE_NOTES.md` 顶部新增对应版本章节（包含根因、修改内容、真机验证、产物 SHA-256）
- 打包后的 `module.prop` 由 `build.py --version`/`MODULE_VERSION` 自动生成

### 更新日志 / Release 正文规则（必须遵守）

- **覆盖范围**：更新日志必须覆盖「上一个 GitHub Release/Tag」到当前版本之间的**全部**改动；如果中间有未单独发版的小版本（例如 `2026.12.29.1`、`2026.12.29.2`、`2026.12.29.3` 只发布了 `.3`），必须把前两个小版本的改动一起汇总，不能只写最后一个小版本的 delta。用 `git log <上一个_tag>..HEAD` 核对。
- **展示顺序**：先给简练、用户可感知的**功能更新**（每个功能一句话说清“修了什么/现在能怎样”）；再放真机验证与产物校验；最后单独设「技术变更（实现细节）」章节，集中放 provider/engine/参数/文件/函数级细节。不要把技术细节混进功能条目。
- **内部小版本**：`RELEASE_NOTES.md` 里保留中间小版本章节供追溯，但标注“未单独发布，改动已汇总至 <最终版本>”，避免用户以为遗漏。
- GitHub Release 正文与 `RELEASE_NOTES.md` 顶部聚合章节保持一致。

## 4. 构建与验证（在内层仓库执行）

```sh
cd /Users/cui0v0/Documents/编程/MiAirDrop-5.15/miairdrop-5.15

python3 -B tools/build.py --test-only

python3 -B tools/build.py \
  --kmods out/kmods \
  --blobs ../MiAirDrop-2026.12.21.8/firmware

shasum -a 256 out/MiAirDrop-<version>.zip
python3 -B tools/verify.py out/MiAirDrop-<version>.zip
```

- 三个 `.ko` 在 `out/kmods/`（`qca_cld3_kiwi_v2.ko`、`wonder.ko`、`mhifix.ko`），打包时需要 `--kmods` 与 `--blobs`，否则 `build.py` 不会生成 ZIP。
- 只有改动了内核/provider 源码时才重编 kmod，入口见 README §4.1 与记忆中的 `build-ishtar-kmods.py`。
- ZIP 不进入 Git（`.gitignore` 忽略 `/out/`、`*.zip`、`*.ko`），通过 GitHub Release 资产发布。

## 5. 提交、打标签、推送

确认差异符合预期后，只提交仓库跟踪文件：

```sh
git add -u                      # 只要改已有文件；新增源码请显式 git add <path>
git status --short              # 再检查一次，确保没有大文件/参考目录
git commit -m "修复/新增说明，发布 <version>"
git tag <version>               # 轻量标签，与历史 tag 风格一致
git push origin main
git push origin <version>
```

- 不要提交 `.DS_Store`、`out/`、`*.zip`、`*.ko`、父层的参考目录。
- commit 信息沿用中文说明 + “发布 <version>”。
- 推送成功标志：`main` 与标签都显示在 `origin`，且 `git status` 干净。

## 6. 创建 GitHub Release 并上传 ZIP

Release 约定（与已有 `2026.12.25.1` / `2026.12.28.2` 一致）：

- Tag：`<version>`（例如 `2026.12.29.3`）
- Title：`MiAirDrop-5.15 v<version>`
- Asset：`out/MiAirDrop-<version>.zip`，上传后核对大小与 SHA-256
- Body：取 `RELEASE_NOTES.md` 顶部该版本章节；如果中间有未单独发过 Release 的版本（如 `2026.12.29.2`），要在正文中补充说明“本版同时包含其改动”

### 认证说明（2026-12-29 实测）

- `git push` 可以直接使用 macOS keychain 中保存的凭证（`credential.helper=osxkeychain`）。
- `gh` CLI 可能未登录；用 `git credential fill` 取出的 token 可能没有 `read:org` scope，导致 `gh auth login --with-token` 报 `missing required scope 'read:org'`。
- 因此可以用 GitHub REST API，并把 token 通过 stdin 交给 `curl -K -`，**不要把 token 打印到终端或写入仓库**：

```sh
# 示例：创建 Release（payload 文件由 RELEASE_NOTES.md 生成，不含敏感信息）
printf 'protocol=https\nhost=github.com\n\n' \
  | git credential fill \
  | sed -n 's/^password=//p' \
  | awk '{printf "header = \"Authorization: Bearer %s\"\n", $0}' \
  | curl -K - -sS -X POST \
      -H 'Accept: application/vnd.github+json' \
      -H 'Content-Type: application/json' \
      --data-binary @/tmp/release_payload.json \
      https://api.github.com/repos/cui0v0/MiAirDrop-5.15/releases

# 上传资产（假设 Release ID 为 <release_id>）
printf 'protocol=https\nhost=github.com\n\n' \
  | git credential fill \
  | sed -n 's/^password=//p' \
  | awk '{printf "header = \"Authorization: Bearer %s\"\n", $0}' \
  | curl -K - -sS -X POST \
      -H 'Accept: application/vnd.github+json' \
      -H 'Content-Type: application/zip' \
      --data-binary @out/MiAirDrop-<version>.zip \
      'https://uploads.github.com/repos/cui0v0/MiAirDrop-5.15/releases/<release_id>/assets?name=MiAirDrop-<version>.zip'
```

也可以直接在 GitHub 网页创建同样的 Tag/Title，并上传 ZIP；关键是 tag、title、资产文件名和 SHA-256 对应。

### 发包后校验

```sh
curl -sS https://api.github.com/repos/cui0v0/MiAirDrop-5.15/releases/tags/<version>
# 确认 tag_name、name、assets[].name / size / state == uploaded
shasum -a 256 out/MiAirDrop-<version>.zip
```

下载资产后也可再算一次 SHA-256，与 `RELEASE_NOTES.md` 中记录一致即可。

## 7. 已知历史与注意点

- `2026.12.28.2` 的提交由上层仓库创建并推送，内层仓库只 `fetch` 到了 `origin/main` 而没有本地提交；因此本次发布前曾需要在内层仓库对齐 `origin/main`。以后统一只在内层仓库操作即可避免。
- 不要为了“整理仓库”删除上层参考目录或执行 `rm -rf`；它们可能被构建脚本引用（例如 `--blobs ../MiAirDrop-2026.12.21.8/firmware`）。
- 发包前务必确认 `tools/verify.py out/MiAirDrop-<version>.zip` 与 `tools/build.py --test-only` 都 PASS。
