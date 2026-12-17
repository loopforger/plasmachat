(() => {
  "use strict";

  const appEl = document.getElementById("chat-app");
  if (!appEl) return;

  const CURRENT_USER_ID = Number(appEl.dataset.userId);
  const CURRENT_USERNAME = appEl.dataset.username;
  const CURRENT_FULL_NAME = appEl.dataset.fullName || CURRENT_USERNAME;

  const wsStatusBadge = document.getElementById("ws-status-badge");
  const publicRoomList = document.getElementById("public-room-list");
  const privateRoomList = document.getElementById("private-room-list");
  const createRoomForm = document.getElementById("create-room-form");
  const newRoomNameInput = document.getElementById("new-room-name");
  const addFriendForm = document.getElementById("add-friend-form");
  const friendUsernameInput = document.getElementById("friend-username-input");
  const friendFeedback = document.getElementById("friend-feedback");
  const friendList = document.getElementById("friend-list");
  const friendsCountBadge = document.getElementById("friends-count-badge");
  const activeRoomTitle = document.getElementById("active-room-title");
  const activeRoomSubtitle = document.getElementById("active-room-subtitle");
  const onlineMembersPill = document.getElementById("online-members-pill");
  const leaveRoomBtn = document.getElementById("leave-room-btn");
  const historyLoader = document.getElementById("history-loader");
  const messageList = document.getElementById("message-list");
  const typingIndicator = document.getElementById("typing-indicator");
  const messageForm = document.getElementById("message-form");
  const messageInput = document.getElementById("message-input");
  const sendBtn = document.getElementById("send-btn");
  const attachBtn = document.getElementById("attach-btn");
  const fileInput = document.getElementById("file-input");
  const pendingFileChip = document.getElementById("pending-file-chip");
  const pendingFileName = document.getElementById("pending-file-name");
  const clearFileBtn = document.getElementById("clear-file-btn");
  const errorAlert = document.getElementById("chat-error-alert");
  const searchForm = document.getElementById("search-form");
  const searchInput = document.getElementById("search-input");
  const searchBtn = document.getElementById("search-btn");
  const searchResultsPanel = document.getElementById("search-results-panel");
  const searchResultsTitle = document.getElementById("search-results-title");
  const searchResultsList = document.getElementById("search-results-list");
  const clearSearchBtn = document.getElementById("clear-search-btn");
  const sidebarPanel = document.getElementById("sidebar-panel");
  const toggleSidebarBtn = document.getElementById("toggle-sidebar-btn");
  const activeRoomIcon = document.getElementById("active-room-icon");

  const state = {
    rooms: [],
    friends: [],
    activeRoomId: null,
    roomMembers: [],
    onlineUserIds: new Set(),
    messages: [],
    hasMoreHistory: false,
    nextBeforeId: null,
    loadingHistory: false,
    lastKnownMessageId: null,
    typingUsers: new Map(), // userId -> { username, timer }
    lastTypingSentAt: 0,
    typingIdleTimer: null,
    pendingFileUrl: "",
    socket: null,
    reconnectAttempt: 0,
    reconnectTimer: null,
    heartbeatTimer: null,
  };

  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) return meta.content;
    const match = document.cookie.match(/csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  async function apiFetch(url, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.method && options.method !== "GET") {
      headers.set("X-CSRFToken", getCsrfToken());
    }
    const resp = await fetch(url, { credentials: "same-origin", ...options, headers });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const errMsg = data.detail || data.file || data.name || JSON.stringify(data) || "Request failed";
      throw new Error(errMsg);
    }
    return data;
  }

  function showError(msg) {
    errorAlert.textContent = msg;
    errorAlert.classList.remove("d-none");
    setTimeout(() => errorAlert.classList.add("d-none"), 4000);
  }

  // Decode server-escaped entities ONLY for safe assignment into DOM .textContent (no innerHTML).
  function decodeForTextContent(escapedStr) {
    if (!escapedStr) return "";
    const entities = {
      "&amp;": "&",
      "&lt;": "<",
      "&gt;": ">",
      "&quot;": '"',
      "&#x27;": "'",
      "&#39;": "'",
    };
    return String(escapedStr).replace(
      /&(?:amp|lt|gt|quot|#x27|#39);/g,
      (match) => entities[match] || match
    );
  }

  function isSafeUrl(url) {
    if (!url) return false;
    return url.startsWith("/media/") || url.startsWith("https://") || url.startsWith("http://");
  }

  function isImageUrl(url) {
    return /\.(jpg|jpeg|png|gif|webp)(\?.*)?$/i.test(url);
  }

  function formatTime(isoStr) {
    try {
      return new Date(isoStr).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    } catch {
      return "";
    }
  }

  function renderStatusSpan(status) {
    const span = document.createElement("span");
    span.className = "ms-1 msg-status-badge";
    if (status === "read") {
      span.classList.add("msg-status-read");
      span.textContent = "✓✓";
      span.title = "Read";
    } else if (status === "delivered") {
      span.textContent = "✓✓";
      span.title = "Delivered";
    } else {
      span.textContent = "✓";
      span.title = "Sent";
    }
    return span;
  }

  const QUICK_EMOJIS = ["👍", "❤️", "😂", "🎉"];

  function sendReaction(messageId, emoji) {
    if (!state.activeRoomId || !state.socket || state.socket.readyState !== WebSocket.OPEN) return;
    state.socket.send(
      JSON.stringify({
        type: "message.reaction",
        room_id: state.activeRoomId,
        message_id: messageId,
        emoji,
      })
    );
  }

  function renderReactionsBar(msg) {
    const bar = document.createElement("div");
    bar.className = "msg-reactions align-items-center";

    for (const r of msg.reactions || []) {
      const reactedByMe = Array.isArray(r.user_ids) && r.user_ids.includes(CURRENT_USER_ID);
      const pill = document.createElement("button");
      pill.type = "button";
      pill.className = `btn btn-sm reaction-pill ${
        reactedByMe ? "btn-primary" : "btn-outline-secondary bg-white"
      }`;
      pill.textContent = `${r.emoji} ${r.count}`;
      pill.addEventListener("click", () => sendReaction(msg.id, r.emoji));
      bar.appendChild(pill);
    }

    const picker = document.createElement("span");
    picker.className = "reaction-picker";
    for (const emoji of QUICK_EMOJIS) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-sm btn-light border reaction-add-btn";
      btn.textContent = emoji;
      btn.title = `React with ${emoji}`;
      btn.addEventListener("click", () => sendReaction(msg.id, emoji));
      picker.appendChild(btn);
    }
    bar.appendChild(picker);
    return bar;
  }

  function updateMessageReactions(messageId, reactions) {
    const msg = state.messages.find((m) => m.id === messageId);
    if (msg) {
      msg.reactions = reactions;
    }
    const row = messageList.querySelector(`[data-message-id="${messageId}"]`);
    if (!row) return;
    const oldBar = row.querySelector(".msg-reactions");
    const newBar = renderReactionsBar({ id: messageId, reactions });
    if (oldBar) {
      row.replaceChild(newBar, oldBar);
    } else {
      row.appendChild(newBar);
    }
  }

  function sendMessageEdit(messageId, newContent) {
    if (!state.activeRoomId || !state.socket || state.socket.readyState !== WebSocket.OPEN) return;
    state.socket.send(
      JSON.stringify({
        type: "message.edit",
        room_id: state.activeRoomId,
        message_id: messageId,
        content: newContent,
      })
    );
  }

  function sendMessageDelete(messageId) {
    if (!state.activeRoomId || !state.socket || state.socket.readyState !== WebSocket.OPEN) return;
    state.socket.send(
      JSON.stringify({
        type: "message.delete",
        room_id: state.activeRoomId,
        message_id: messageId,
      })
    );
  }

  function replaceMessageRow(msg) {
    const row = messageList.querySelector(`[data-message-id="${msg.id}"]`);
    if (row) {
      row.replaceWith(buildMessageElement(msg));
    }
  }

  const AVATAR_COLORS = ["#4f46e5", "#0891b2", "#059669", "#d97706", "#db2777", "#7c3aed"];

  function getAvatarColor(name) {
    let hash = 0;
    const str = String(name || "U");
    for (let i = 0; i < str.length; i += 1) {
      hash = (hash * 31 + str.charCodeAt(i)) % AVATAR_COLORS.length;
    }
    return AVATAR_COLORS[Math.abs(hash)];
  }

  function formatDateLabel(isoStr) {
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return "";
    const today = new Date();
    const yesterday = new Date();
    yesterday.setDate(today.getDate() - 1);
    if (d.toDateString() === today.toDateString()) return "Today";
    if (d.toDateString() === yesterday.toDateString()) return "Yesterday";
    return d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
  }

  function createAvatarBadge(username) {
    const badge = document.createElement("span");
    badge.className = "avatar-circle";
    badge.style.backgroundColor = getAvatarColor(username);
    badge.textContent = (username || "U").charAt(0).toUpperCase();
    return badge;
  }

  function buildMessageElement(msg) {
    const isOwn = Number(msg.sender_id) === CURRENT_USER_ID;
    const row = document.createElement("div");
    row.className = `msg-row ${isOwn ? "own" : "other"}`;
    row.dataset.messageId = String(msg.id);

    const contentWrap = document.createElement("div");
    contentWrap.className = "msg-content-wrap";

    if (!isOwn) {
      contentWrap.appendChild(createAvatarBadge(msg.sender_full_name || msg.sender_username || "User"));
    }

    const bubble = document.createElement("div");
    bubble.className = "msg-bubble";

    if (!isOwn) {
      const senderEl = document.createElement("div");
      senderEl.className = "fw-semibold small mb-1 d-flex align-items-baseline gap-1";
      senderEl.style.color = getAvatarColor(msg.sender_full_name || msg.sender_username || "User");
      const displayName = msg.sender_full_name || msg.sender_username || "User";
      const nameSpan = document.createElement("span");
      nameSpan.textContent = displayName;
      senderEl.appendChild(nameSpan);
      if (msg.sender_username && msg.sender_full_name && msg.sender_full_name !== msg.sender_username) {
        const handleSpan = document.createElement("span");
        handleSpan.className = "text-muted fw-normal";
        handleSpan.style.fontSize = "0.72rem";
        handleSpan.textContent = `@${msg.sender_username}`;
        senderEl.appendChild(handleSpan);
      }
      bubble.appendChild(senderEl);
    }

    if (msg.is_deleted) {
      const deletedEl = document.createElement("div");
      deletedEl.className = "fst-italic opacity-75 small";
      deletedEl.textContent = "This message was deleted";
      bubble.appendChild(deletedEl);
    } else {
      if (msg.content) {
        const bodyEl = document.createElement("div");
        bodyEl.className = "msg-body-text";
        bodyEl.textContent = decodeForTextContent(msg.content);
        bubble.appendChild(bodyEl);
      }

      if (isSafeUrl(msg.file_url)) {
        if (isImageUrl(msg.file_url)) {
          const link = document.createElement("a");
          link.href = msg.file_url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          const img = document.createElement("img");
          img.src = msg.file_url;
          img.alt = "Shared image";
          img.className = "chat-attachment-img";
          link.appendChild(img);
          bubble.appendChild(link);
        } else {
          const link = document.createElement("a");
          link.href = msg.file_url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.className = "attachment-chip-link";
          link.textContent = "Download attachment";
          bubble.appendChild(link);
        }
      }
    }

    const meta = document.createElement("div");
    meta.className = "msg-meta d-flex align-items-center";
    const timeSpan = document.createElement("span");
    timeSpan.textContent = formatTime(msg.created_at) + (msg.edited_at && !msg.is_deleted ? " (edited)" : "");
    meta.appendChild(timeSpan);
    if (isOwn && !msg.is_deleted) {
      meta.appendChild(renderStatusSpan(msg.status));
    }

    if (isOwn && !msg.is_deleted) {
      const actions = document.createElement("span");
      actions.className = "msg-actions";

      if (msg.content) {
        const editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "btn btn-link text-secondary text-decoration-none msg-action-btn";
        editBtn.textContent = "Edit";
        editBtn.addEventListener("click", () => {
          const bodyEl = bubble.querySelector(".msg-body-text");
          if (!bodyEl) return;
          const editor = document.createElement("form");
          editor.className = "d-flex gap-1 mt-1";
          const inp = document.createElement("input");
          inp.type = "text";
          inp.className = "form-control form-control-sm";
          inp.value = decodeForTextContent(msg.content);
          inp.maxLength = 4000;
          const saveBtn = document.createElement("button");
          saveBtn.type = "submit";
          saveBtn.className = "btn btn-light btn-sm";
          saveBtn.textContent = "Save";
          const cancelBtn = document.createElement("button");
          cancelBtn.type = "button";
          cancelBtn.className = "btn btn-outline-light btn-sm";
          cancelBtn.textContent = "Cancel";
          cancelBtn.addEventListener("click", () => replaceMessageRow(msg));
          editor.addEventListener("submit", (ev) => {
            ev.preventDefault();
            const val = inp.value.trim();
            if (val) sendMessageEdit(msg.id, val);
          });
          editor.appendChild(inp);
          editor.appendChild(saveBtn);
          editor.appendChild(cancelBtn);
          bodyEl.replaceWith(editor);
          inp.focus();
        });
        actions.appendChild(editBtn);
      }

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-link text-danger text-decoration-none msg-action-btn";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", () => sendMessageDelete(msg.id));
      actions.appendChild(delBtn);

      meta.appendChild(actions);
    }

    contentWrap.appendChild(bubble);
    row.appendChild(contentWrap);
    if (!msg.is_deleted) {
      row.appendChild(renderReactionsBar(msg));
    }
    row.appendChild(meta);
    return row;
  }

  function renderAllMessages(scrollToBottom = true) {
    messageList.textContent = "";
    if (!state.activeRoomId) {
      const empty = document.createElement("div");
      empty.className = "empty-chat-state text-center m-auto";
      const title = document.createElement("h6");
      title.className = "fw-semibold mb-1";
      title.textContent = "Your workspace is ready";
      const sub = document.createElement("p");
      sub.className = "text-muted small mb-0";
      sub.textContent = "Join a public room or pick a teammate to start a 1-to-1 chat.";
      empty.appendChild(title);
      empty.appendChild(sub);
      messageList.appendChild(empty);
      return;
    }
    if (state.messages.length === 0) {
      const empty = document.createElement("div");
      empty.className = "text-center text-muted m-auto";
      empty.textContent = "No messages yet. Say hello!";
      messageList.appendChild(empty);
      return;
    }

    const frag = document.createDocumentFragment();
    let lastDateLabel = "";
    for (const msg of state.messages) {
      const dateLabel = formatDateLabel(msg.created_at);
      if (dateLabel && dateLabel !== lastDateLabel) {
        lastDateLabel = dateLabel;
        const divider = document.createElement("div");
        divider.className = "date-divider";
        divider.textContent = dateLabel;
        frag.appendChild(divider);
      }
      frag.appendChild(buildMessageElement(msg));
    }
    messageList.appendChild(frag);

    if (scrollToBottom) {
      messageList.scrollTop = messageList.scrollHeight;
    }
  }

  function appendMessage(msg) {
    if (state.messages.some((m) => m.id === msg.id)) return;
    if (state.messages.length === 0) {
      messageList.textContent = "";
    }
    state.messages.push(msg);
    state.lastKnownMessageId = Math.max(state.lastKnownMessageId || 0, msg.id);

    const nearBottom =
      messageList.scrollHeight - messageList.scrollTop - messageList.clientHeight < 120;
    messageList.appendChild(buildMessageElement(msg));
    if (nearBottom || Number(msg.sender_id) === CURRENT_USER_ID) {
      messageList.scrollTop = messageList.scrollHeight;
    }
  }

  function updateMessageStatuses(messageIds, newStatus) {
    const rank = { sent: 1, delivered: 2, read: 3 };
    for (const msg of state.messages) {
      if (!messageIds.includes(msg.id)) continue;
      if ((rank[newStatus] || 0) <= (rank[msg.status] || 0)) continue;
      msg.status = newStatus;
      if (Number(msg.sender_id) === CURRENT_USER_ID) {
        const row = messageList.querySelector(`[data-message-id="${msg.id}"]`);
        const meta = row && row.querySelector(".msg-meta");
        const oldBadge = meta && meta.querySelector(".msg-status-badge");
        if (meta && oldBadge) {
          meta.replaceChild(renderStatusSpan(newStatus), oldBadge);
        }
      }
    }
  }

  function renderRooms() {
    publicRoomList.textContent = "";
    privateRoomList.textContent = "";

    for (const room of state.rooms) {
      const item = document.createElement("div");
      item.className = "room-item";
      if (room.id === state.activeRoomId) {
        item.classList.add("active");
      }

      const labelBtn = document.createElement("button");
      labelBtn.type = "button";
      labelBtn.className = "btn btn-link text-decoration-none text-start p-0 flex-grow-1 text-truncate room-label-btn";

      if (room.is_private && room.other_user_id) {
        const dot = document.createElement("span");
        dot.className = `presence-dot ${state.onlineUserIds.has(room.other_user_id) ? "online" : ""}`;
        labelBtn.appendChild(dot);
      }

      const nameText = document.createTextNode(
        (room.is_private ? "" : "# ") + decodeForTextContent(room.display_name)
      );
      labelBtn.appendChild(nameText);

      if (room.is_member) {
        labelBtn.addEventListener("click", () => selectRoom(room.id));
        item.appendChild(labelBtn);
        if (room.unread_count > 0 && room.id !== state.activeRoomId) {
          const unreadBadge = document.createElement("span");
          unreadBadge.className = "badge rounded-pill bg-danger ms-2";
          unreadBadge.textContent = room.unread_count > 99 ? "99+" : String(room.unread_count);
          item.appendChild(unreadBadge);
        }
      } else {
        item.appendChild(labelBtn);
        const joinBtn = document.createElement("button");
        joinBtn.type = "button";
        joinBtn.className = "btn btn-outline-primary btn-sm rounded-pill px-2 py-0 ms-2";
        joinBtn.textContent = "Join";
        joinBtn.addEventListener("click", () => joinAndOpenRoom(room.id));
        item.appendChild(joinBtn);
      }

      if (room.is_private) {
        privateRoomList.appendChild(item);
      } else {
        publicRoomList.appendChild(item);
      }
    }
  }

  function updateOnlineMembersPill() {
    if (!state.activeRoomId || state.roomMembers.length === 0) {
      onlineMembersPill.classList.add("d-none");
      return;
    }
    const onlineCount = state.roomMembers.filter(
      (m) => m.id === CURRENT_USER_ID || state.onlineUserIds.has(m.id)
    ).length;
    onlineMembersPill.textContent = `${onlineCount}/${state.roomMembers.length} online`;
    onlineMembersPill.classList.remove("d-none");
  }

  function showFriendFeedback(message, isError = false) {
    if (!friendFeedback) return;
    friendFeedback.textContent = message;
    friendFeedback.className = `small mb-2 ${isError ? "text-danger" : "text-success"}`;
    friendFeedback.classList.remove("d-none");
    setTimeout(() => friendFeedback.classList.add("d-none"), 3500);
  }

  function renderFriends() {
    if (!friendList) return;
    friendList.textContent = "";
    if (friendsCountBadge) {
      friendsCountBadge.textContent = String(state.friends.length);
    }

    if (state.friends.length === 0) {
      const empty = document.createElement("div");
      empty.className = "text-muted small py-1";
      empty.textContent = "No friends yet. Add someone by @username.";
      friendList.appendChild(empty);
      return;
    }

    for (const friend of state.friends) {
      const row = document.createElement("div");
      row.className = "friend-item";

      const info = document.createElement("div");
      info.className = "d-flex align-items-center gap-2 text-truncate";

      const dot = document.createElement("span");
      dot.className = `presence-dot ${state.onlineUserIds.has(friend.id) ? "online" : ""}`;
      info.appendChild(dot);

      const textBox = document.createElement("div");
      textBox.className = "text-truncate";
      const nameEl = document.createElement("div");
      nameEl.className = "small fw-semibold text-truncate";
      nameEl.textContent = friend.full_name || friend.username;
      const handleEl = document.createElement("div");
      handleEl.className = "friend-handle text-truncate";
      handleEl.textContent = `@${friend.username}`;
      textBox.appendChild(nameEl);
      textBox.appendChild(handleEl);
      info.appendChild(textBox);

      const btns = document.createElement("div");
      btns.className = "d-flex align-items-center gap-1 flex-shrink-0";

      const chatBtn = document.createElement("button");
      chatBtn.type = "button";
      chatBtn.className = "btn btn-outline-primary btn-sm rounded-pill px-2 py-0";
      chatBtn.textContent = "Chat";
      chatBtn.addEventListener("click", () => startPrivateChat(friend.id));

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "btn btn-link text-muted text-decoration-none p-0 px-1";
      removeBtn.title = "Remove friend";
      removeBtn.textContent = "×";
      removeBtn.addEventListener("click", async () => {
        try {
          await apiFetch(`/accounts/api/friends/${friend.id}/`, { method: "DELETE" });
          await loadFriends();
        } catch (err) {
          showError(err.message);
        }
      });

      btns.appendChild(chatBtn);
      btns.appendChild(removeBtn);
      row.appendChild(info);
      row.appendChild(btns);
      friendList.appendChild(row);
    }
  }

  async function loadFriends() {
    state.friends = await apiFetch("/accounts/api/friends/");
    renderFriends();
  }

  async function startPrivateChat(userId) {
    try {
      const room = await apiFetch("/api/rooms/private/", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_id: userId }),
      });
      if (state.socket && state.socket.readyState === WebSocket.OPEN) {
        state.socket.send(JSON.stringify({ type: "room.subscribe", room_id: room.id }));
      }
      await loadRooms();
      await selectRoom(room.id);
    } catch (err) {
      showError(err.message);
    }
  }

  async function loadRooms() {
    state.rooms = await apiFetch("/api/rooms/");
    renderRooms();
  }

  async function joinAndOpenRoom(roomId) {
    try {
      await apiFetch(`/api/rooms/${roomId}/join/`, { method: "POST" });
      if (state.socket && state.socket.readyState === WebSocket.OPEN) {
        state.socket.send(JSON.stringify({ type: "room.subscribe", room_id: roomId }));
      }
      await loadRooms();
      await selectRoom(roomId);
    } catch (err) {
      showError(err.message);
    }
  }

  async function selectRoom(roomId) {
    const room = state.rooms.find((r) => r.id === roomId);
    if (!room || !room.is_member) return;

    state.activeRoomId = roomId;
    state.messages = [];
    state.hasMoreHistory = false;
    state.nextBeforeId = null;
    state.lastKnownMessageId = null;
    clearTypingIndicators();
    renderRooms();

    const cleanName = decodeForTextContent(room.display_name);
    activeRoomTitle.textContent = (room.is_private ? "" : "# ") + cleanName;
    activeRoomSubtitle.textContent = room.is_private
      ? (room.other_username ? `@${room.other_username} • Private 1-to-1 chat` : "Private 1-to-1 chat")
      : "Public room";
    if (activeRoomIcon) {
      activeRoomIcon.textContent = room.is_private ? cleanName.charAt(0).toUpperCase() : "#";
    }
    if (sidebarPanel) {
      sidebarPanel.classList.remove("show-mobile");
    }
    leaveRoomBtn.classList.toggle("d-none", room.is_private);
    messageInput.disabled = false;
    sendBtn.disabled = false;
    attachBtn.disabled = false;
    searchInput.disabled = false;
    searchBtn.disabled = false;
    clearSearchResults();

    try {
      const [history, members] = await Promise.all([
        apiFetch(`/api/rooms/${roomId}/messages/?limit=30`),
        apiFetch(`/api/rooms/${roomId}/members/`),
      ]);
      state.messages = history.messages;
      state.hasMoreHistory = history.has_more;
      state.nextBeforeId = history.next_before;
      state.roomMembers = members;
      if (state.messages.length > 0) {
        state.lastKnownMessageId = state.messages[state.messages.length - 1].id;
        markRoomRead(roomId, state.lastKnownMessageId);
      }
      room.unread_count = 0;
      renderRooms();
      renderAllMessages(true);
      updateOnlineMembersPill();
    } catch (err) {
      showError(err.message);
    }
  }

  async function loadOlderMessages() {
    if (!state.activeRoomId || !state.hasMoreHistory || state.loadingHistory || !state.nextBeforeId) {
      return;
    }
    state.loadingHistory = true;
    historyLoader.classList.remove("d-none");
    const prevHeight = messageList.scrollHeight;

    try {
      const data = await apiFetch(
        `/api/rooms/${state.activeRoomId}/messages/?before=${state.nextBeforeId}&limit=30`
      );
      state.hasMoreHistory = data.has_more;
      state.nextBeforeId = data.next_before;

      if (data.messages.length > 0) {
        state.messages = [...data.messages, ...state.messages];
        renderAllMessages(false);
        messageList.scrollTop = messageList.scrollHeight - prevHeight;
      }
    } catch (err) {
      showError(err.message);
    } finally {
      state.loadingHistory = false;
      historyLoader.classList.add("d-none");
    }
  }

  async function backfillMissedMessages() {
    if (!state.activeRoomId || !state.lastKnownMessageId) return;
    try {
      const data = await apiFetch(
        `/api/rooms/${state.activeRoomId}/messages/?after=${state.lastKnownMessageId}&limit=100`
      );
      for (const msg of data.messages) {
        appendMessage(msg);
      }
      if (data.messages.length > 0 && state.lastKnownMessageId) {
        markRoomRead(state.activeRoomId, state.lastKnownMessageId);
      }
    } catch (err) {
      showError(err.message);
    }
  }

  function markRoomRead(roomId, upToId) {
    if (!state.socket || state.socket.readyState !== WebSocket.OPEN || !upToId) return;
    state.socket.send(
      JSON.stringify({
        type: "message.read",
        room_id: roomId,
        up_to_id: upToId,
      })
    );
  }

  function renderTypingIndicator() {
    const names = Array.from(state.typingUsers.values()).map((entry) => entry.username);
    if (names.length === 0) {
      typingIndicator.textContent = "";
    } else if (names.length === 1) {
      typingIndicator.textContent = `${names[0]} is typing...`;
    } else {
      typingIndicator.textContent = `${names.join(", ")} are typing...`;
    }
  }

  function setTypingUser(userId, username, isTyping, expiresInSec = 3) {
    const existing = state.typingUsers.get(userId);
    if (existing && existing.timer) clearTimeout(existing.timer);

    if (!isTyping) {
      state.typingUsers.delete(userId);
      renderTypingIndicator();
      return;
    }

    const timer = setTimeout(() => {
      state.typingUsers.delete(userId);
      renderTypingIndicator();
    }, (expiresInSec + 0.5) * 1000);

    state.typingUsers.set(userId, { username, timer });
    renderTypingIndicator();
  }

  function clearTypingIndicators() {
    for (const entry of state.typingUsers.values()) {
      if (entry.timer) clearTimeout(entry.timer);
    }
    state.typingUsers.clear();
    renderTypingIndicator();
  }

  function connectWebSocket() {
    if (state.reconnectTimer) {
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = null;
    }

    const scheme = window.location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${scheme}://${window.location.host}/ws/chat/`);
    state.socket = ws;

    ws.onopen = async () => {
      const wasReconnect = state.reconnectAttempt > 0;
      state.reconnectAttempt = 0;
      wsStatusBadge.className = "badge rounded-pill bg-success";
      wsStatusBadge.textContent = "Connected";

      if (state.heartbeatTimer) clearInterval(state.heartbeatTimer);
      state.heartbeatTimer = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "presence.update", action: "ping" }));
        }
      }, 25000);

      if (wasReconnect) {
        await loadRooms();
        await backfillMissedMessages();
      }
    };

    ws.onmessage = (event) => {
      let data;
      try {
        data = JSON.parse(event.data);
      } catch {
        return;
      }

      if (data.type === "chat.message" && data.message) {
        if (data.message.room_id === state.activeRoomId) {
          appendMessage(data.message);
          if (Number(data.message.sender_id) !== CURRENT_USER_ID) {
            markRoomRead(state.activeRoomId, data.message.id);
          }
        } else if (Number(data.message.sender_id) !== CURRENT_USER_ID) {
          const targetRoom = state.rooms.find((r) => r.id === data.message.room_id);
          if (targetRoom) {
            targetRoom.unread_count = (targetRoom.unread_count || 0) + 1;
            renderRooms();
          } else {
            loadRooms().catch(() => {});
          }
        }
      } else if (data.type === "presence.update") {
        if (Array.isArray(data.online_user_ids)) {
          state.onlineUserIds = new Set(data.online_user_ids);
          renderRooms();
          renderFriends();
          updateOnlineMembersPill();
        } else if (data.user_id && data.status) {
          if (data.status === "online") {
            state.onlineUserIds.add(data.user_id);
          } else {
            state.onlineUserIds.delete(data.user_id);
          }
          renderRooms();
          renderFriends();
          updateOnlineMembersPill();
        }
      } else if (data.type === "typing.start") {
        if (data.room_id === state.activeRoomId) {
          setTypingUser(data.user_id, data.full_name || data.username, true, data.expires_in || 3);
        }
      } else if (data.type === "typing.stop") {
        if (data.room_id === state.activeRoomId) {
          setTypingUser(data.user_id, data.full_name || data.username, false);
        }
      } else if (data.type === "message.read") {
        if (data.room_id === state.activeRoomId && Array.isArray(data.message_ids)) {
          updateMessageStatuses(data.message_ids, data.status);
        }
        if (data.status === "read" && Number(data.user_id) === CURRENT_USER_ID) {
          const readRoom = state.rooms.find((r) => r.id === data.room_id);
          if (readRoom && readRoom.unread_count > 0) {
            readRoom.unread_count = 0;
            renderRooms();
          }
        }
      } else if (data.type === "message.reaction") {
        if (data.room_id === state.activeRoomId && Array.isArray(data.reactions)) {
          updateMessageReactions(data.message_id, data.reactions);
        }
      } else if (data.type === "message.edit") {
        if (data.room_id === state.activeRoomId) {
          const msg = state.messages.find((m) => m.id === data.message_id);
          if (msg) {
            msg.content = data.content;
            msg.edited_at = data.edited_at;
            replaceMessageRow(msg);
          }
        }
      } else if (data.type === "message.delete") {
        if (data.room_id === state.activeRoomId) {
          const msg = state.messages.find((m) => m.id === data.message_id);
          if (msg) {
            msg.is_deleted = true;
            msg.content = "";
            msg.file_url = "";
            msg.reactions = [];
            replaceMessageRow(msg);
          }
        }
      } else if (data.type === "error" && data.detail) {
        showError(data.detail);
      }
    };

    ws.onclose = () => {
      if (state.heartbeatTimer) {
        clearInterval(state.heartbeatTimer);
        state.heartbeatTimer = null;
      }
      wsStatusBadge.className = "badge rounded-pill bg-warning text-dark";
      wsStatusBadge.textContent = "Reconnecting...";

      const baseDelay = Math.min(30000, 1000 * Math.pow(2, state.reconnectAttempt));
      const jitter = Math.floor(Math.random() * 500);
      state.reconnectAttempt += 1;
      state.reconnectTimer = setTimeout(connectWebSocket, baseDelay + jitter);
    };
  }

  // Event listeners
  if (toggleSidebarBtn && sidebarPanel) {
    toggleSidebarBtn.addEventListener("click", () => {
      sidebarPanel.classList.toggle("show-mobile");
    });
  }

  createRoomForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = newRoomNameInput.value.trim();
    if (!name) return;
    try {
      const created = await apiFetch("/api/rooms/", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      newRoomNameInput.value = "";
      if (state.socket && state.socket.readyState === WebSocket.OPEN) {
        state.socket.send(JSON.stringify({ type: "room.subscribe", room_id: created.id }));
      }
      await loadRooms();
      await selectRoom(created.id);
    } catch (err) {
      showError(err.message);
    }
  });

  if (addFriendForm) {
    addFriendForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const username = friendUsernameInput.value.trim().replace(/^@+/, "");
      if (!username) return;
      try {
        const res = await apiFetch("/accounts/api/friends/add/", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username }),
        });
        friendUsernameInput.value = "";
        await loadFriends();
        showFriendFeedback(
          res.added
            ? `Added ${res.full_name || res.username} (@${res.username})`
            : `${res.full_name || res.username} is already in your friends`
        );
      } catch (err) {
        showFriendFeedback(err.message, true);
      }
    });
  }

  leaveRoomBtn.addEventListener("click", async () => {
    if (!state.activeRoomId) return;
    try {
      await apiFetch(`/api/rooms/${state.activeRoomId}/leave/`, { method: "POST" });
      state.activeRoomId = null;
      state.messages = [];
      state.roomMembers = [];
      activeRoomTitle.textContent = "Select a room to start chatting";
      activeRoomSubtitle.textContent = "";
      leaveRoomBtn.classList.add("d-none");
      onlineMembersPill.classList.add("d-none");
      messageInput.disabled = true;
      sendBtn.disabled = true;
      attachBtn.disabled = true;
      searchInput.disabled = true;
      searchBtn.disabled = true;
      clearSearchResults();
      renderAllMessages(false);
      await loadRooms();
    } catch (err) {
      showError(err.message);
    }
  });

  messageList.addEventListener("scroll", () => {
    if (messageList.scrollTop <= 40) {
      loadOlderMessages();
    }
  });

  messageInput.addEventListener("input", () => {
    if (!state.activeRoomId || !state.socket || state.socket.readyState !== WebSocket.OPEN) return;
    const now = Date.now();
    if (now - state.lastTypingSentAt > 1200) {
      state.lastTypingSentAt = now;
      state.socket.send(JSON.stringify({ type: "typing.start", room_id: state.activeRoomId }));
    }
    clearTimeout(state.typingIdleTimer);
    state.typingIdleTimer = setTimeout(() => {
      if (state.socket && state.socket.readyState === WebSocket.OPEN && state.activeRoomId) {
        state.socket.send(JSON.stringify({ type: "typing.stop", room_id: state.activeRoomId }));
      }
    }, 2500);
  });

  attachBtn.addEventListener("click", () => fileInput.click());

  fileInput.addEventListener("change", async () => {
    const file = fileInput.files[0];
    if (!file || !state.activeRoomId) return;
    const formData = new FormData();
    formData.append("file", file);
    formData.append("room_id", String(state.activeRoomId));
    try {
      const uploaded = await apiFetch("/api/upload/", { method: "POST", body: formData });
      state.pendingFileUrl = uploaded.file_url;
      pendingFileName.textContent = uploaded.file_name || file.name;
      pendingFileChip.classList.remove("d-none");
    } catch (err) {
      showError(err.message);
    } finally {
      fileInput.value = "";
    }
  });

  clearFileBtn.addEventListener("click", () => {
    state.pendingFileUrl = "";
    pendingFileChip.classList.add("d-none");
  });

  function clearSearchResults() {
    searchResultsPanel.classList.add("d-none");
    searchResultsList.textContent = "";
    searchInput.value = "";
  }

  clearSearchBtn.addEventListener("click", clearSearchResults);

  searchForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeRoomId) return;
    const q = searchInput.value.trim();
    if (q.length < 2) {
      showError("Enter at least 2 characters to search.");
      return;
    }
    try {
      const data = await apiFetch(
        `/api/rooms/${state.activeRoomId}/search/?q=${encodeURIComponent(q)}`
      );
      searchResultsList.textContent = "";
      searchResultsTitle.textContent = `Search "${q}" (${data.results.length})`;
      if (data.results.length === 0) {
        const empty = document.createElement("div");
        empty.className = "text-muted";
        empty.textContent = "No matching messages found.";
        searchResultsList.appendChild(empty);
      } else {
        for (const msg of data.results) {
          const itemBtn = document.createElement("button");
          itemBtn.type = "button";
          itemBtn.className = "btn btn-sm btn-outline-secondary text-start text-truncate";
          itemBtn.textContent = `${msg.sender_full_name || msg.sender_username}: ${decodeForTextContent(msg.content)} (${formatTime(msg.created_at)})`;
          itemBtn.addEventListener("click", () => {
            const targetRow = messageList.querySelector(`[data-message-id="${msg.id}"]`);
            if (targetRow) {
              targetRow.scrollIntoView({ behavior: "smooth", block: "center" });
              targetRow.classList.add("highlight");
              setTimeout(() => targetRow.classList.remove("highlight"), 2000);
            }
          });
          searchResultsList.appendChild(itemBtn);
        }
      }
      searchResultsPanel.classList.remove("d-none");
    } catch (err) {
      showError(err.message);
    }
  });

  messageForm.addEventListener("submit", (e) => {
    e.preventDefault();
    if (!state.activeRoomId || !state.socket || state.socket.readyState !== WebSocket.OPEN) {
      showError("WebSocket is not connected yet.");
      return;
    }
    const content = messageInput.value.trim();
    const fileUrl = state.pendingFileUrl;
    if (!content && !fileUrl) return;

    state.socket.send(
      JSON.stringify({
        type: "chat.message",
        room_id: state.activeRoomId,
        content,
        file_url: fileUrl,
      })
    );

    messageInput.value = "";
    state.pendingFileUrl = "";
    pendingFileChip.classList.add("d-none");
    clearTimeout(state.typingIdleTimer);
  });

  // Boot
  Promise.all([loadRooms(), loadFriends()])
    .then(() => connectWebSocket())
    .catch((err) => showError(err.message));
})();
