# CHUNK-ROUTE CR-2 + CR-3（2026-12-13）

**状态：** ✅ 收口  

## CR-2

- `app/search/chunk_markdown.py` · `chunk_markdown_headers`（H1～H3；跳过代码围栏）  
- 夹具：`tests/fixtures/chunk_route/`  

## CR-3

- `chunk_file` → `chunk_text_by_strategy`  
- `SEARCH_CHUNK_MODE` 支持 `auto`（`.env.example` / config 注释）  
- 默认仍 `line`  

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_chunk_route_cr0.py tests/test_chunk_route.py tests/test_chunk_markdown.py tests/test_chunk_file_mode.py tests/test_chunk_ast.py -q
```
