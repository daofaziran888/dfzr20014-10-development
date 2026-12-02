# 物流承运商招标调度服务

货主发布运输需求，承运商参与竞标报价，系统根据报价时效和运力评分自动匹配中标方并生成调度指令，衔接电子运单和签收对账。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 货损代办授权

货损事件按「运单 + 受损件 + 办理动作」划分代办权限：委托人把指定件的核验交给一位质检员，质检员在授权范围内核验受损件与签收异议，回执可交给收货方核对。

- `POST /api/damage_delegation` 登记授权（`关联运单`、`委托人`、`质检员`、`破损件数` 或 `受权件序号`、`允许动作`），再执行 `授权代办` 生效、`收回授权` 收回；两者都只能由委托人本人办理。
- `POST /api/damage_verification` 登记核验（`关联运单`、`受损件序号`、`核验结论`、`证据摘要`），`提交凭证` 后由有权限的经办人 `确认核验`。同一件只认第一份生效的最终结论，其余同件记录转为「已失效」但保留证据。
- 经办人通过 `X-Actor` 请求头或请求体的 `actor` 字段传入；服务会把动作按「委托人 / 质检员」角色记入 `damage_audit`，历史可区分甲、乙各自的动作。
- 授权只管本运单的指定件和核验动作：委托不能延伸到其他运单，也不能用于批准付款（`生成结算`）或替收货方结案。
- 收回授权会把尚未形成结论的记录冻结为「已失效」，已正式受理并确认的核验与证据仍可查阅。

核对接口：

```sh
curl http://127.0.0.1:8000/api/damage/receipts/1        # 货损代办回执：需要核验件、结论采纳、未结件数
curl http://127.0.0.1:8000/api/damage/receipts/1/history # 按运单查看代办历史
curl http://127.0.0.1:8000/api/damage/pending            # 尚未形成有效结论的货损件数
```

签收单的 `异常备注` 决定结案条件：备注涉及破损、受潮、缺失等货损且点明件数或件号时，必须等对应件全部存在生效的最终核验，收货方才能 `确认签收`；备注不含货损则不额外阻断。

