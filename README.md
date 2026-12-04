# pairwise-share-card-params

## 领域

应用开发

## 主题

分享卡片参数与落地

## 说明

落地按参数路由、参数按编码规范、打开按一次性消费。

## 目录

- `web/__init__.py`
- `web/sharecard.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_sharecard.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
