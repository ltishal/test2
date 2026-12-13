# alpha — архетип `strict`

корректный ответ: валидный JSON и блок протокола

Офлайн-прогон на scripted-провайдере: проверяет сам харнесс и показывает, как выглядит каждая поломка. Цифры НЕ описывают ни одну реальную модель.

## Сводка

| путь | ходов | протокол ок | состояние применилось | «мёртвая» дельта | провал | fallback | вызовов модели |
|---|---|---|---|---|---|---|---|
| extract | 8 | 8/8 | 8/8 | 0 | 0 | 0 | 8 |
| inline | 8 | 8/8 | 8/8 | 0 | 0 | 0 | 8 |

## По ходам

| ход | путь | протокол | применилось | вызовов | finish | ошибка |
|---|---|---|---|---|---|---|
| damage | extract | да | да | 1 | stop |  |
| damage | inline | да | да | 1 | stop |  |
| heal | extract | да | да | 1 | stop |  |
| heal | inline | да | да | 1 | stop |  |
| travel | extract | да | да | 1 | stop |  |
| travel | inline | да | да | 1 | stop |  |
| scene | extract | да | да | 1 | stop |  |
| scene | inline | да | да | 1 | stop |  |
| note | extract | да | да | 1 | stop |  |
| note | inline | да | да | 1 | stop |  |
| skill | extract | да | да | 1 | stop |  |
| skill | inline | да | да | 1 | stop |  |
| quest | extract | да | да | 1 | stop |  |
| quest | inline | да | да | 1 | stop |  |
| noop | extract | да | да | 1 | stop |  |
| noop | inline | да | да | 1 | stop |  |

# alpha — архетип `fenced`

JSON в ```json-обёртке (extract-путь это терпит)

Офлайн-прогон на scripted-провайдере: проверяет сам харнесс и показывает, как выглядит каждая поломка. Цифры НЕ описывают ни одну реальную модель.

## Сводка

| путь | ходов | протокол ок | состояние применилось | «мёртвая» дельта | провал | fallback | вызовов модели |
|---|---|---|---|---|---|---|---|
| extract | 8 | 8/8 | 8/8 | 0 | 0 | 0 | 8 |
| inline | 8 | 0/8 | 0/8 | 0 | 8 | 8 | 8 |

## По ходам

| ход | путь | протокол | применилось | вызовов | finish | ошибка |
|---|---|---|---|---|---|---|
| damage | extract | да | да | 1 | stop |  |
| damage | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| heal | extract | да | да | 1 | stop |  |
| heal | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| travel | extract | да | да | 1 | stop |  |
| travel | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| scene | extract | да | да | 1 | stop |  |
| scene | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| note | extract | да | да | 1 | stop |  |
| note | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| skill | extract | да | да | 1 | stop |  |
| skill | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| quest | extract | да | да | 1 | stop |  |
| quest | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| noop | extract | да | да | 1 | stop |  |
| noop | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |

# alpha — архетип `chatty`

JSON с пояснением перед ним (extract-путь это терпит)

Офлайн-прогон на scripted-провайдере: проверяет сам харнесс и показывает, как выглядит каждая поломка. Цифры НЕ описывают ни одну реальную модель.

## Сводка

| путь | ходов | протокол ок | состояние применилось | «мёртвая» дельта | провал | fallback | вызовов модели |
|---|---|---|---|---|---|---|---|
| extract | 8 | 8/8 | 8/8 | 0 | 0 | 0 | 8 |
| inline | 8 | 0/8 | 0/8 | 0 | 8 | 8 | 8 |

## По ходам

| ход | путь | протокол | применилось | вызовов | finish | ошибка |
|---|---|---|---|---|---|---|
| damage | extract | да | да | 1 | stop |  |
| damage | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| heal | extract | да | да | 1 | stop |  |
| heal | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| travel | extract | да | да | 1 | stop |  |
| travel | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| scene | extract | да | да | 1 | stop |  |
| scene | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| note | extract | да | да | 1 | stop |  |
| note | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| skill | extract | да | да | 1 | stop |  |
| skill | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| quest | extract | да | да | 1 | stop |  |
| quest | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| noop | extract | да | да | 1 | stop |  |
| noop | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |

# alpha — архетип `string-numbers`

числа строками: парсится, но в соло молча не применяется

Офлайн-прогон на scripted-провайдере: проверяет сам харнесс и показывает, как выглядит каждая поломка. Цифры НЕ описывают ни одну реальную модель.

## Сводка

| путь | ходов | протокол ок | состояние применилось | «мёртвая» дельта | провал | fallback | вызовов модели |
|---|---|---|---|---|---|---|---|
| extract | 8 | 8/8 | 5/8 | 3 | 3 | 0 | 8 |
| inline | 8 | 6/8 | 5/8 | 1 | 3 | 2 | 8 |

## По ходам

| ход | путь | протокол | применилось | вызовов | finish | ошибка |
|---|---|---|---|---|---|---|
| damage | extract | да | нет | 1 | stop |  |
| damage | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| heal | extract | да | нет | 1 | stop |  |
| heal | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| travel | extract | да | нет | 1 | stop |  |
| travel | inline | да | нет | 1 | stop |  |
| scene | extract | да | да | 1 | stop |  |
| scene | inline | да | да | 1 | stop |  |
| note | extract | да | да | 1 | stop |  |
| note | inline | да | да | 1 | stop |  |
| skill | extract | да | да | 1 | stop |  |
| skill | inline | да | да | 1 | stop |  |
| quest | extract | да | да | 1 | stop |  |
| quest | inline | да | да | 1 | stop |  |
| noop | extract | да | да | 1 | stop |  |
| noop | inline | да | да | 1 | stop |  |

# alpha — архетип `unknown-keys`

лишний ключ: соло применяет, co-op отбраковывает

Офлайн-прогон на scripted-провайдере: проверяет сам харнесс и показывает, как выглядит каждая поломка. Цифры НЕ описывают ни одну реальную модель.

## Сводка

| путь | ходов | протокол ок | состояние применилось | «мёртвая» дельта | провал | fallback | вызовов модели |
|---|---|---|---|---|---|---|---|
| extract | 8 | 8/8 | 8/8 | 0 | 0 | 0 | 8 |
| inline | 8 | 0/8 | 0/8 | 0 | 8 | 8 | 8 |

## По ходам

| ход | путь | протокол | применилось | вызовов | finish | ошибка |
|---|---|---|---|---|---|---|
| damage | extract | да | да | 1 | stop |  |
| damage | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| heal | extract | да | да | 1 | stop |  |
| heal | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| travel | extract | да | да | 1 | stop |  |
| travel | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| scene | extract | да | да | 1 | stop |  |
| scene | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| note | extract | да | да | 1 | stop |  |
| note | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| skill | extract | да | да | 1 | stop |  |
| skill | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| quest | extract | да | да | 1 | stop |  |
| quest | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| noop | extract | да | да | 1 | stop |  |
| noop | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |

# alpha — архетип `trailing-comma`

висячая запятая: JSON не парсится ни там, ни там

Офлайн-прогон на scripted-провайдере: проверяет сам харнесс и показывает, как выглядит каждая поломка. Цифры НЕ описывают ни одну реальную модель.

## Сводка

| путь | ходов | протокол ок | состояние применилось | «мёртвая» дельта | провал | fallback | вызовов модели |
|---|---|---|---|---|---|---|---|
| extract | 8 | 0/8 | 0/8 | 0 | 8 | 0 | 16 |
| inline | 8 | 0/8 | 0/8 | 0 | 8 | 8 | 8 |

## По ходам

| ход | путь | протокол | применилось | вызовов | finish | ошибка |
|---|---|---|---|---|---|---|
| damage | extract | нет | нет | 2 | stop,stop | JSONDecodeError: Illegal trailing comma before end of object |
| damage | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| heal | extract | нет | нет | 2 | stop,stop | JSONDecodeError: Illegal trailing comma before end of object |
| heal | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| travel | extract | нет | нет | 2 | stop,stop | JSONDecodeError: Illegal trailing comma before end of object |
| travel | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| scene | extract | нет | нет | 2 | stop,stop | JSONDecodeError: Illegal trailing comma before end of object |
| scene | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| note | extract | нет | нет | 2 | stop,stop | JSONDecodeError: Illegal trailing comma before end of object |
| note | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| skill | extract | нет | нет | 2 | stop,stop | JSONDecodeError: Illegal trailing comma before end of object |
| skill | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| quest | extract | нет | нет | 2 | stop,stop | JSONDecodeError: Illegal trailing comma before end of object |
| quest | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |
| noop | extract | нет | нет | 2 | stop,stop | JSONDecodeError: Illegal trailing comma before end of object |
| noop | inline | нет | нет | 1 | stop | блок есть, но отклонён (JSON или validate_delta) |

# alpha — архетип `truncated`

обрыв по max_tokens: ретрай и StateUnavailable

Офлайн-прогон на scripted-провайдере: проверяет сам харнесс и показывает, как выглядит каждая поломка. Цифры НЕ описывают ни одну реальную модель.

## Сводка

| путь | ходов | протокол ок | состояние применилось | «мёртвая» дельта | провал | fallback | вызовов модели |
|---|---|---|---|---|---|---|---|
| extract | 8 | 0/8 | 0/8 | 0 | 8 | 0 | 16 |
| inline | 8 | 0/8 | 0/8 | 0 | 8 | 8 | 8 |

## По ходам

| ход | путь | протокол | применилось | вызовов | finish | ошибка |
|---|---|---|---|---|---|---|
| damage | extract | нет | нет | 2 | length,length | ValueError: обрезано по лимиту |
| damage | inline | нет | нет | 1 | length | блок есть, но отклонён (JSON или validate_delta) |
| heal | extract | нет | нет | 2 | length,length | ValueError: обрезано по лимиту |
| heal | inline | нет | нет | 1 | length | блок есть, но отклонён (JSON или validate_delta) |
| travel | extract | нет | нет | 2 | length,length | ValueError: обрезано по лимиту |
| travel | inline | нет | нет | 1 | length | блок есть, но отклонён (JSON или validate_delta) |
| scene | extract | нет | нет | 2 | length,length | ValueError: обрезано по лимиту |
| scene | inline | нет | нет | 1 | length | блок есть, но отклонён (JSON или validate_delta) |
| note | extract | нет | нет | 2 | length,length | ValueError: обрезано по лимиту |
| note | inline | нет | нет | 1 | length | блок есть, но отклонён (JSON или validate_delta) |
| skill | extract | нет | нет | 2 | length,length | ValueError: обрезано по лимиту |
| skill | inline | нет | нет | 1 | length | блок есть, но отклонён (JSON или validate_delta) |
| quest | extract | нет | нет | 2 | length,length | ValueError: обрезано по лимиту |
| quest | inline | нет | нет | 1 | length | блок есть, но отклонён (JSON или validate_delta) |
| noop | extract | нет | нет | 2 | length,length | ValueError: обрезано по лимиту |
| noop | inline | нет | нет | 1 | length | блок есть, но отклонён (JSON или validate_delta) |

# alpha — архетип `no-inline`

нет блока [[STATE_DELTA]] в нарративе

Офлайн-прогон на scripted-провайдере: проверяет сам харнесс и показывает, как выглядит каждая поломка. Цифры НЕ описывают ни одну реальную модель.

## Сводка

| путь | ходов | протокол ок | состояние применилось | «мёртвая» дельта | провал | fallback | вызовов модели |
|---|---|---|---|---|---|---|---|
| extract | 8 | 8/8 | 8/8 | 0 | 0 | 0 | 8 |
| inline | 8 | 0/8 | 0/8 | 0 | 8 | 8 | 8 |

## По ходам

| ход | путь | протокол | применилось | вызовов | finish | ошибка |
|---|---|---|---|---|---|---|
| damage | extract | да | да | 1 | stop |  |
| damage | inline | нет | нет | 1 | stop | блок [[STATE_DELTA]] отсутствует |
| heal | extract | да | да | 1 | stop |  |
| heal | inline | нет | нет | 1 | stop | блок [[STATE_DELTA]] отсутствует |
| travel | extract | да | да | 1 | stop |  |
| travel | inline | нет | нет | 1 | stop | блок [[STATE_DELTA]] отсутствует |
| scene | extract | да | да | 1 | stop |  |
| scene | inline | нет | нет | 1 | stop | блок [[STATE_DELTA]] отсутствует |
| note | extract | да | да | 1 | stop |  |
| note | inline | нет | нет | 1 | stop | блок [[STATE_DELTA]] отсутствует |
| skill | extract | да | да | 1 | stop |  |
| skill | inline | нет | нет | 1 | stop | блок [[STATE_DELTA]] отсутствует |
| quest | extract | да | да | 1 | stop |  |
| quest | inline | нет | нет | 1 | stop | блок [[STATE_DELTA]] отсутствует |
| noop | extract | да | да | 1 | stop |  |
| noop | inline | нет | нет | 1 | stop | блок [[STATE_DELTA]] отсутствует |
