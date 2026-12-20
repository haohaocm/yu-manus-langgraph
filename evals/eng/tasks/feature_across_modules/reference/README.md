# orders demo

- `models.Order`：订单，包含若干 `LineItem`。
- `service.order_total(order)`：计算订单总价。

## 折扣码

创建订单时可传 `discount_code`（如 `Order("o1", items, discount_code="SAVE10")`），
`order_total` 会按 `service.DISCOUNTS` 打折；未知折扣码抛 `ValueError`。
