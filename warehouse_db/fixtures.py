from datetime import datetime, timedelta, timezone
from random import Random

from psycopg import sql

from .db import discrepancies


COLUMNS = {
    'material_categories': 'id code name',
    'units': 'id code name',
    'materials': 'id sku name category_id unit_id is_active min_stock',
    'shops': 'id code name',
    'locations': 'id address is_active',
    'receipts': 'id number status created_at posted_at',
    'receipt_lines': 'id receipt_id material_id quantity location_id',
    'lots': 'id receipt_line_id received_at',
    'stock_balances': 'lot_id location_id quantity',
    'issue_requests': 'id number shop_id status created_at submitted_at approved_at rejected_at',
    'issue_request_lines': 'id request_id material_id quantity',
    'issues': 'id number request_id posted_at',
    'issue_lines': 'id issue_id request_line_id',
    'stock_movements': 'id movement_type lot_id quantity moved_at from_location_id to_location_id issue_line_id',
}
BASE = datetime(2025, 1, 5, 8, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


class Dataset:
    def __init__(self):
        self.rows = {table: [] for table in COLUMNS}

    def add(self, table, *values):
        rows = self.rows[table]
        row_id = len(rows) + 1
        rows.append((row_id, *values))
        return row_id

    def receive(self, material, cell, at, quantity):
        number = len(self.rows['receipts']) + 1
        receipt = self.add('receipts', f'R-{number:07}', 'POSTED', at - HOUR, at)
        line = self.add('receipt_lines', receipt, material, quantity, cell)
        lot = self.add('lots', line, at)
        self.add('stock_movements', 'RECEIPT', lot, quantity, at, None, cell, None)
        return lot

    def request(self, shop, status, at, lines):
        number = len(self.rows['issue_requests']) + 1
        submitted = at + HOUR if status != 'DRAFT' else None
        approved = at + 2 * HOUR if status in ('APPROVED', 'ISSUED') else None
        rejected = at + 2 * HOUR if status == 'REJECTED' else None
        request = self.add('issue_requests', f'Q-{number:07}', shop, status, at, submitted, approved, rejected)
        return request, [self.add('issue_request_lines', request, material, quantity) for material, quantity in lines]

    def issue(self, request, allocations, at):
        number = len(self.rows['issues']) + 1
        issue = self.add('issues', f'I-{number:07}', request, at)
        for request_line, picks in allocations:
            line = self.add('issue_lines', issue, request_line)
            for lot, cell, quantity in picks:
                self.add('stock_movements', 'ISSUE', lot, quantity, at, cell, None, line)

    def balance(self, lot, cell, quantity):
        self.rows['stock_balances'].append((lot, cell, quantity))


def control():
    data = Dataset()
    data.add('material_categories', 'MET', 'Металлопрокат')
    data.add('units', 'kg', 'килограмм')
    data.add('shops', 'MECH', 'Механический цех')
    data.add('shops', 'ASM', 'Сборочный цех')
    data.add('locations', 'А-02-03', True)
    data.add('locations', 'Б-02-03', True)
    data.add('materials', 'ROD', 'Пруток стальной', 1, 1, True, 30)
    data.add('materials', 'WIRE', 'Проволока без движения', 1, 1, True, 5)
    data.add('materials', 'SHEET', 'Лист стальной', 1, 1, True, 2)

    lot = data.receive(1, 1, BASE, 100)
    data.add('stock_movements', 'TRANSFER', lot, 40, BASE + HOUR, 1, 2, None)
    request, lines = data.request(1, 'ISSUED', BASE, [(1, 70)])
    data.issue(request, [(lines[0], [(lot, 1, 60), (lot, 2, 10)])], BASE + 3 * HOUR)
    data.balance(lot, 1, 0)
    data.balance(lot, 2, 30)

    february = BASE + timedelta(days=31)
    lot = data.receive(3, 1, february, 12)
    request, lines = data.request(2, 'ISSUED', february, [(3, 12)])
    data.issue(request, [(lines[0], [(lot, 1, 12)])], february + 3 * HOUR)
    data.balance(lot, 1, 0)
    data.request(1, 'APPROVED', february, [(1, 80), (2, 3)])
    data.request(2, 'REJECTED', february, [(3, 5)])
    data.request(2, 'DRAFT', february, [(3, 1)])
    data.request(2, 'SUBMITTED', february, [(3, 2)])
    return data


def generated(size, seed):
    """Generate size independent receipt/transfer/request scenarios plus an exact threshold case."""
    rng = Random(seed)
    data = Dataset()
    groups = [('Пруток', 'MET', 'Металлопрокат', 1), ('Крепёж', 'FIX', 'Крепёж', 2),
              ('Уплотнитель', 'RUB', 'Резинотехнические изделия', 3)]
    for _, code, name, _ in groups:
        data.add('material_categories', code, name)
    for code, name in [('kg', 'килограмм'), ('pcs', 'штука'), ('m', 'метр')]:
        data.add('units', code, name)
    for code, name in [('MECH', 'Механический'), ('ASM', 'Сборочный'), ('FORGE', 'Кузнечный'),
                       ('TOOL', 'Инструментальный'), ('WELD', 'Сварочный'), ('REPAIR', 'Ремонтный')]:
        data.add('shops', code, f'{name} цех')
    for cell in range(48):
        data.add('locations', f'{chr(1040 + cell // 12)}-{cell % 12 // 3 + 1:02}-{cell % 3 + 1:02}', True)
    for variant in range(min(240, max(12, size // 8))):
        name, code, _, group = groups[variant % len(groups)]
        data.add('materials', f'{code}-{variant + 1:04}', f'{name} типоразмер {variant + 1}', group, group, True, 50)
    material_count = len(data.rows['materials'])
    threshold = data.add('materials', 'THRESHOLD', 'Лист на пороге', 1, 1, True, 30)
    data.balance(data.receive(threshold, 1, BASE, 30), 1, 30)

    open_by_material = [[] for _ in range(material_count + 1)]
    step = timedelta(hours=max(1, 2880 // size))
    for scenario in range(size):
        material = scenario % material_count + 1
        at = BASE + scenario * step
        first = rng.randrange(1, 48)
        second = rng.randrange(first + 1, 49)
        total = rng.randint(80, 160)
        moved = rng.randint(25, 40)
        lot = data.receive(material, first, at, total)
        data.add('stock_movements', 'TRANSFER', lot, moved, at + HOUR, first, second, None)
        available_first = total - moved
        available_second = moved
        shop = rng.randint(1, 6)

        if scenario % 10 < 7:
            # Shipping all positive stock for this material preserves FIFO even when an earlier lot exists.
            earlier = [data.rows['stock_balances'][index] for index in open_by_material[material]]
            for index in open_by_material[material]:
                old_lot, old_cell, _ = data.rows['stock_balances'][index]
                data.rows['stock_balances'][index] = (old_lot, old_cell, 0)
            open_by_material[material].clear()
            picks = [*earlier, (lot, first, available_first), (lot, second, moved - 20)]
            picks.sort(key=lambda pick: (data.rows['lots'][pick[0] - 1][2], pick[0], pick[1]))
            request, lines = data.request(shop, 'ISSUED', at, [(material, sum(pick[2] for pick in picks))])
            data.issue(request, [(lines[0], picks)], at + 3 * HOUR)
            available_first, available_second = 0, 20
        else:
            status = 'APPROVED' if scenario % 250 == 7 else ('DRAFT', 'SUBMITTED', 'REJECTED')[scenario % 3]
            data.request(shop, status, at, [(material, total + 1), (threshold, 50)])

        if available_first:
            open_by_material[material].append(len(data.rows['stock_balances']))
        data.balance(lot, first, available_first)
        open_by_material[material].append(len(data.rows['stock_balances']))
        data.balance(lot, second, available_second)
    return data


def load(conn, data, *, legacy=False):
    counts = {table: len(rows) for table, rows in data.rows.items()}
    with conn.transaction():
        guarded = conn.execute('SELECT max(version) >= 4 AS enabled FROM schema_migrations').fetchone()['enabled']
        line_tables = ('receipt_lines', 'issue_request_lines') if guarded else ()
        for table in line_tables:
            conn.execute(sql.SQL('ALTER TABLE {} DISABLE TRIGGER draft_lines').format(sql.Identifier(table)))
        with conn.cursor() as cursor:
            for table, names in COLUMNS.items():
                columns = names.split()
                rows = data.rows[table]
                if legacy and table == 'materials':
                    columns = columns[:-1]
                    rows = [row[:-1] for row in rows]
                statement = sql.SQL('COPY {} ({}) FROM STDIN').format(
                    sql.Identifier(table), sql.SQL(', ').join(map(sql.Identifier, columns)))
                with cursor.copy(statement) as stream:
                    for row in rows:
                        stream.write_row(row)
                if columns[0] == 'id' and rows:
                    # ALTER SEQUENCE RESTART is transactional, unlike setval().
                    sequence = cursor.execute('SELECT pg_get_serial_sequence(%s, %s) AS name', (table, 'id')).fetchone()['name']
                    schema, _, name = sequence.partition('.')
                    cursor.execute(sql.SQL('ALTER SEQUENCE {} RESTART WITH {}').format(
                        sql.Identifier(schema, name), sql.Literal(len(rows) + 1)))
        for table in line_tables:
            conn.execute(sql.SQL('ALTER TABLE {} ENABLE TRIGGER draft_lines').format(sql.Identifier(table)))
        if discrepancies(conn):
            raise ValueError('Fixture movements and balances differ')
    return counts
