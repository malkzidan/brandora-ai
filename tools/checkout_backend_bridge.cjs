/* Offline verification only. Real compiled Backend services, synthetic persistence.
 * No PrismaClient construction, database connection, HTTP listener or message sender.
 */
const path = require('node:path');
const readline = require('node:readline');
const { randomUUID } = require('node:crypto');
const root = path.resolve(process.argv[2]);
const load = (file) => require(path.join(root, 'dist', file));
const { Prisma } = load('generated/prisma/client.js');
const { CustomerCheckoutService } = load(
  'conversations/customer-checkout.service.js',
);
const { ConversationsAiStore } = load(
  'conversations/conversations-ai.store.js',
);
const { MessagesService } = load('messages/messages.service.js');
const { OrdersService } = load('orders/orders.service.js');
const { AiService } = load('ai/ai.service.js');
const { validateAiResponse } = load('ai/ai-response.js');
let messages = [],
  orders = [],
  conversations = [],
  products = [];
let clock = new Date('2026-10-16T00:00:00Z');
const copy = (v) =>
  v instanceof Date
    ? new Date(v)
    : v instanceof Prisma.Decimal
      ? new Prisma.Decimal(v)
      : Array.isArray(v)
        ? v.map(copy)
        : v && typeof v === 'object'
          ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, copy(x)]))
          : v;
function matches(row, where = {}) {
  return Object.entries(where).every(([key, value]) => {
    if (key === 'OR') return value.some((term) => matches(row, term));
    if (key === 'AND') return value.every((term) => matches(row, term));
    if (key === 'conversation')
      return matches(
        conversations.find((c) => c.id === row.conversationId) ?? {},
        value,
      );
    if (key === 'aiMeta') return row.aiMeta?.checkoutContext != null;
    const actual = row[key] ?? null;
    if (value instanceof Date)
      return actual instanceof Date && actual.getTime() === value.getTime();
    if (value && typeof value === 'object') {
      if ('lt' in value && !(actual < value.lt)) return false;
      if ('gt' in value && !(actual > value.gt)) return false;
      if ('not' in value && actual === value.not) return false;
      if ('in' in value && !value.in.includes(actual)) return false;
      return true;
    }
    return actual === value;
  });
}
function project(row, select) {
  if (!row) return null;
  if (!select) return row;
  return Object.fromEntries(
    Object.entries(select).map(([key, spec]) => {
      let value = row[key];
      if (key === 'conversation')
        value = conversations.find((c) => c.id === row.conversationId);
      if (key === 'orders')
        value = orders.filter((o) => o.conversationId === row.id);
      return [
        key,
        spec === true
          ? value
          : Array.isArray(value)
            ? value
                .slice(0, spec.take ?? value.length)
                .map((r) => project(r, spec.select))
            : project(value, spec.select),
      ];
    }),
  );
}
function update(row, data) {
  for (const [key, value] of Object.entries(data))
    row[key] =
      value && typeof value === 'object' && 'increment' in value
        ? (row[key] ?? 0) + value.increment
        : copy(value);
}
function presentOrder(row) {
  return {
    ...row,
    customer: {
      id: row.customerId,
      phone: '201000000001',
      name: 'Synthetic customer',
    },
    items: [...row.items].sort((a, b) => a.position - b.position),
  };
}
const db = {
  $queryRaw: async () => [],
  $transaction: async (fn) => {
    const backup = copy({ messages, orders, conversations });
    try {
      return await fn(db);
    } catch (error) {
      ({ messages, orders, conversations } = backup);
      throw error;
    }
  },
  conversation: {
    findFirst: async ({ where, select }) =>
      project(
        conversations.find((row) => matches(row, where)),
        select,
      ),
    updateMany: async ({ where, data }) => {
      const rows = conversations.filter((row) => matches(row, where));
      rows.forEach((row) => update(row, data));
      return { count: rows.length };
    },
  },
  message: {
    findFirst: async ({ where, select }) =>
      project(
        messages.find((row) => matches(row, where)),
        select,
      ),
    count: async ({ where }) =>
      messages.filter((row) => matches(row, where)).length,
    findMany: async ({ where, select, take, skip = 0, orderBy }) => {
      let rows = messages.filter((row) => matches(row, where));
      if (orderBy)
        rows = [...rows].sort(
          (a, b) => b.createdAt - a.createdAt || b.id.localeCompare(a.id),
        );
      return rows
        .slice(skip, take === undefined ? undefined : skip + take)
        .map((row) => project(row, select));
    },
    create: async ({ data, select }) => {
      if (
        messages.some(
          (m) =>
            m.replyToMessageId && m.replyToMessageId === data.replyToMessageId,
        )
      )
        throw { code: 'P2002' };
      const row = {
        id: randomUUID(),
        externalMessageId: null,
        messageType: 'TEXT',
        createdAt: new Date(clock.getTime() + 100),
        ...copy(data),
      };
      messages.push(row);
      return project(row, select);
    },
  },
  productVariant: {
    findFirst: async ({ where }) => {
      const parent = products.find(
        (p) => p.id === where.productId && p.businessId === where.businessId,
      );
      const variant = parent?.variants.find((v) => v.id === where.id);
      return variant
        ? {
            ...copy(variant),
            unitPrice:
              variant.unitPrice === null
                ? null
                : new Prisma.Decimal(variant.unitPrice),
            product: {
              ...copy(parent),
              basePrice:
                parent.basePrice === null
                  ? null
                  : new Prisma.Decimal(parent.basePrice),
            },
          }
        : null;
    },
  },
  order: {
    findFirst: async ({ where, select, include }) => {
      const row = orders.find((o) => matches(o, where));
      return row ? (include ? presentOrder(row) : project(row, select)) : null;
    },
    create: async ({ data, select }) => {
      if (
        orders.some(
          (o) =>
            o.sourceMessageId === data.sourceMessageId ||
            (data.checkoutSnapshot &&
              o.checkoutSnapshot === data.checkoutSnapshot),
        )
      )
        throw { code: 'P2002' };
      const id = randomUUID();
      const row = {
        version: 0,
        currency: 'EGP',
        requiresReview: false,
        reviewReason: null,
        approvedAt: null,
        completedAt: null,
        completedByUserId: null,
        cancelledByUserId: null,
        cancelledAt: null,
        cancelReason: null,
        createdAt: new Date(clock.getTime() + 50),
        updatedAt: new Date(clock.getTime() + 50),
        ...copy(data),
        id,
        items: data.items.create.map((item) => ({
          id: randomUUID(),
          orderId: id,
          businessId: data.businessId,
          ...copy(item),
        })),
      };
      orders.push(row);
      return project(row, select);
    },
    updateMany: async ({ where, data }) => {
      const rows = orders.filter((o) => matches(o, where));
      rows.forEach((row) => update(row, data));
      return { count: rows.length };
    },
    update: async ({ where, data }) => {
      const row = orders.find((o) => o.id === where.id);
      const { items, ...fields } = data;
      update(row, fields);
      if (items)
        row.items = items.create.map((line) => ({
          id: randomUUID(),
          orderId: row.id,
          businessId: row.businessId,
          ...copy(line),
        }));
      return presentOrder(row);
    },
  },
  orderItem: {
    findMany: async ({ where }) =>
      orders.flatMap((o) => o.items).filter((line) => matches(line, where)),
    deleteMany: async ({ where }) => {
      for (const order of orders)
        order.items = order.items.filter((line) => !matches(line, where));
    },
  },
};
const checkout = new CustomerCheckoutService(db);
const store = new ConversationsAiStore(db, new MessagesService(db), checkout);
const productService = {
  get: async (businessId, productId) => {
    const product = products.find(
      (p) => p.businessId === businessId && p.id === productId,
    );
    if (!product) throw new Error('Synthetic product not found');
    return copy(product);
  },
};
const variantService = {
  get: async (businessId, productId, variantId) => {
    const product = await productService.get(businessId, productId);
    const variant = product.variants.find((v) => v.id === variantId);
    if (!variant) throw new Error('Synthetic variant not found');
    return copy(variant);
  },
};
const inventory = new Proxy(
  {},
  {
    get: () => () => {
      throw new Error('Pending checkout/edit must not mutate inventory');
    },
  },
);
const sender = {
  deliver: async () => {
    throw new Error('Real sending is forbidden in offline verification');
  },
};
const ownerOrders = new OrdersService(
  db,
  productService,
  variantService,
  inventory,
  sender,
);
const ai = new AiService({}, store, productService, variantService, {});
async function execute(command) {
  if (command.action === 'init') {
    products = copy(command.products);
    conversations = command.scopes.map((s) => ({
      id: s.conversationId,
      ...s,
      aiEnabled: true,
      status: 'OPEN',
      purchaseRevision: 0,
      purchaseUpdatedAt: null,
      purchaseUpdateMessageId: null,
      orderSuggestion: null,
      lastMessageAt: null,
      lastCustomerMessageAt: null,
    }));
    return { ready: true };
  }
  if (command.action === 'source') {
    const row = {
      ...command.message,
      createdAt: new Date(command.message.createdAt),
      senderType: 'CUSTOMER',
      messageType: 'TEXT',
    };
    if (!messages.some((m) => m.id === row.id)) messages.push(row);
    clock = row.createdAt;
    return { saved: true };
  }
  if (command.action === 'tool') return ai.tool(command.claims, command.body);
  if (command.action === 'save') {
    const m = await store.current(
      command.businessId,
      command.conversationId,
      command.messageId,
    );
    const saved = await store.saveReply(
      m,
      validateAiResponse(command.response),
    );
    const row = messages.find((r) => r.replyToMessageId === command.messageId);
    if (row) row.status = 'SENT'; // Simulated delivery; never contact Meta.
    return saved;
  }
  if (command.action === 'catalog') {
    const parent = products.find((p) => p.id === command.productId);
    Object.assign(
      parent.variants.find((v) => v.id === command.variantId),
      command.patch,
    );
    return { changed: true };
  }
  if (command.action === 'orders') return orders.map(presentOrder);
  if (command.action === 'edit')
    return ownerOrders.edit(command.businessId, command.orderId, command.dto);
  if (command.action === 'status') {
    const row = orders.find((o) => o.id === command.orderId);
    row.status = command.status;
    return { changed: true };
  }
  if (command.action === 'phrases')
    return load('ai/checkout-contract.js').CUSTOMER_CONFIRMATION_PHRASES;
  throw new Error('Unsupported offline command');
}
(async () => {
  for await (const line of readline.createInterface({ input: process.stdin })) {
    try {
      process.stdout.write(
        JSON.stringify({ result: await execute(JSON.parse(line)) }) + '\n',
      );
    } catch (error) {
      process.stdout.write(
        JSON.stringify({
          error: error.code ?? error.message ?? 'OFFLINE_ERROR',
        }) + '\n',
      );
    }
  }
})().catch(() => {
  process.exitCode = 1;
});
