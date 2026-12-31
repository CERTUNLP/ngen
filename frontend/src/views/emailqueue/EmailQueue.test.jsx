import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { cancelEmail, getEmailMessages, getEmailQueueStats } from "api/services/emailqueue";
import EmailQueue from "./EmailQueue";
import TableEmailQueue from "./TableEmailQueue";

/**
 * The queue shows each control to whoever holds the permission of its action,
 * the same one the api asks for: sending, resending and retrying go with
 * send_emailmessage, and cancelling, a message that waits or one on its way,
 * with cancel_emailmessage. Editing a message (change_emailmessage) shows none.
 */

let user;

// vitest lifts the mocks above the imports
vi.mock("../../store", () => ({
  default: {
    getState: () => ({ account: { user }, message: {} }),
    subscribe: () => () => {}
  }
}));
// the real one imports every view of the app
vi.mock("routes", () => ({ default: [] }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key) => key })
}));
vi.mock("api/services/emailqueue", () => ({
  getEmailMessages: vi.fn(),
  getEmailQueueStats: vi.fn(),
  getEmailFailmsg: vi.fn(),
  sendQueuedEmail: vi.fn(),
  resendEmail: vi.fn(),
  sendAllPending: vi.fn(),
  retryEmail: vi.fn(),
  cancelEmail: vi.fn()
}));
vi.mock("api/services/setting", () => ({ patchSetting: vi.fn() }));
vi.mock("components/Alert/Alert", () => ({ default: () => null }));
vi.mock("components/Pagination/AdvancedPagination", () => ({ default: () => null }));
vi.mock("./DetailModalEmailQueue", () => ({ default: () => null }));

// one message ngen sent per status, a failed one that was already retried,
// and four it received: stored as sent, and three in states they never have
const MESSAGES = ["pending", "sending", "retrying", "sent", "cancelled", "failed", "failed", "sent", "cancelled", "failed", "pending"].map(
  (status, index) => ({
    id: index + 1,
    status,
    subject: status,
    recipients: [{ email: "to@ngen.test" }],
    retried: index === 6,
    is_inbound: index > 6
  })
);

// how many buttons of each action the messages above give: resend for the
// sent and the cancelled one, retry for the failed one that was not retried
// yet, and cancel for the pending one and the two on their way. The received
// ones give none that sends; the pending one can still be cancelled
const CONTROLS = {
  send_now: 1,
  resend: 2,
  retry: 1,
  cancel: 4
};

const countControls = () =>
  Object.fromEntries(
    Object.keys(CONTROLS).map((control) => [
      control,
      screen.queryAllByRole("button", { name: new RegExp(`ngen\\.email_queue\\.${control}$`) }).length
    ])
  );

const renderTable = (permissions, is_superuser = false) => {
  user = { permissions, is_superuser };
  const noop = () => {};
  render(
    <MemoryRouter>
      <TableEmailQueue
        messages={MESSAGES}
        loading={false}
        sendingId={null}
        onSendNow={noop}
        onResend={noop}
        onRetry={noop}
        onCancel={noop}
        onShowDetail={noop}
      />
    </MemoryRouter>
  );
  return countControls();
};

const renderQueue = async (permissions) => {
  user = { permissions, is_superuser: false };
  getEmailQueueStats.mockResolvedValue({ pending: 1, auto_send: true });
  getEmailMessages.mockResolvedValue({ data: { results: MESSAGES, count: MESSAGES.length } });
  render(
    <MemoryRouter>
      <EmailQueue />
    </MemoryRouter>
  );
  await waitFor(() => expect(screen.getByRole("checkbox").checked).toBe(true));
};

beforeEach(() => {
  cleanup();
});

describe("row controls of the email queue", () => {
  it("shows none to who only reads the queue", () => {
    expect(renderTable(["view_emailmessage"])).toEqual({ send_now: 0, resend: 0, retry: 0, cancel: 0 });
  });

  it("shows none to who may queue, edit and delete messages", () => {
    const permissions = ["view_emailmessage", "add_emailmessage", "change_emailmessage", "delete_emailmessage"];
    expect(renderTable(permissions)).toEqual({ send_now: 0, resend: 0, retry: 0, cancel: 0 });
  });

  it("shows sending, resending and retrying with send_emailmessage", () => {
    expect(renderTable(["view_emailmessage", "send_emailmessage"])).toEqual({ ...CONTROLS, cancel: 0 });
  });

  it("shows cancelling, for a message that waits or is on its way, with cancel_emailmessage only", () => {
    expect(renderTable(["view_emailmessage", "cancel_emailmessage"])).toEqual({ send_now: 0, resend: 0, retry: 0, cancel: 4 });
  });

  it("shows no discard control to anybody: it is the same as cancelling", () => {
    renderTable([], true);
    expect(screen.queryAllByRole("button", { name: /discard/ }).length).toBe(0);
  });

  it("shows every control to who holds the two and to a superuser", () => {
    expect(renderTable(["send_emailmessage", "cancel_emailmessage"])).toEqual(CONTROLS);
    cleanup();
    expect(renderTable([], true)).toEqual(CONTROLS);
  });
});

describe("received messages in the email queue", () => {
  it("are told apart from the ones ngen sent", () => {
    renderTable(["view_emailmessage", "send_emailmessage"]);
    expect(screen.getAllByText("ngen.email_queue.received").length).toBe(1);
    expect(screen.getAllByText("ngen.email_queue.sent").length).toBe(1);
  });
});

describe("header controls of the email queue", () => {
  const sendAll = () => screen.queryByRole("button", { name: "ngen.email_queue.send_all" });

  it("hides send all and locks the auto-send switch for who reads and edits the queue", async () => {
    await renderQueue(["view_emailmessage", "change_emailmessage"]);
    expect(sendAll()).toBeNull();
    expect(screen.getByRole("checkbox").disabled).toBe(true);
    expect(screen.queryByTitle("ngen.email_queue.auto_send_read_only")).not.toBeNull();
  });

  it("shows send all with send_emailmessage", async () => {
    await renderQueue(["view_emailmessage", "send_emailmessage"]);
    expect(sendAll()).not.toBeNull();
    expect(screen.getByRole("checkbox").disabled).toBe(true);
  });

  it("cancels the pending message its cancel button belongs to", async () => {
    cancelEmail.mockResolvedValue({ status: "cancelled" });
    await renderQueue(["view_emailmessage", "cancel_emailmessage"]);
    const buttons = await screen.findAllByRole("button", { name: /ngen\.email_queue\.cancel$/ });
    // the first row is the pending message
    fireEvent.click(buttons[0]);
    await waitFor(() => expect(cancelEmail).toHaveBeenCalledWith(MESSAGES[0].id));
    expect(MESSAGES[0].status).toBe("pending");
  });

  it("lets who may change the settings switch auto-send", async () => {
    await renderQueue(["view_emailmessage", "change_constance"]);
    expect(sendAll()).toBeNull();
    expect(screen.getByRole("checkbox").disabled).toBe(false);
    expect(screen.queryByTitle("ngen.email_queue.auto_send_read_only")).toBeNull();
  });
});
