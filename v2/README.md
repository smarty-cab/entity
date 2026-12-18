# Entity v2

Снимок из [smarty-cab/workspace, 3af5658](https://github.com/smarty-cab/workspace/tree/3af565858f691151285880730656c4fef08b9a16).
Файл `.project/contracts/entity-2.schema.json` перенесён побайтно.
Примеры из `examples/entity-2` и векторы из `test/fixtures` находятся в [conformance](conformance).
Идентификатор остаётся `urn:smarty-cab:entity:2`. Открытие документа не переводит его на v3.

Действуют [ограничения v1](../README.md#структура) и четыре дополнительных типа.
Календарная дата записывается как YYYY-MM-DD, местное время как YYYY-MM-DDTHH:MM без зоны.
Boolean в JSON имеет значения true и false, в SQLite 1 и 0. Enum хранит строку value из options.
В [примерах значений](conformance/entity2-values.json) тройка означает вход, значение SQLite и выход.

Для отпечатка рекурсивно отсортируйте ключи объекта как в JS, опустите свойства required со значением false,
сохраните порядок массивов. Алгоритм 2 перед этим убирает верхнее поле $schema, если оно равно ожидаемому
URI версии. Алгоритм 1 сохраняет его. Вычислите SHA-256 от UTF-8 компактного JSON в представлении JSON.stringify.
Новые привязки имеют вид `2:<hex>`. Совместимость со старыми привязками проверяется по
[векторам](conformance/fingerprint-entity2.json), включая ранние привязки v2 с явно заданной схемой.
