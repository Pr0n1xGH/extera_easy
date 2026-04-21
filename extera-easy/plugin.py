import traceback
import threading
import random
import functools
from typing import Any, List, Callable, Optional

from java.util import ArrayList

from base_plugin import BasePlugin, HookResult, HookStrategy, MenuItemData, MenuItemType
from client_utils import send_request, RequestCallback, get_messages_controller, get_last_fragment, get_account_instance, get_user_config
from android_utils import run_on_ui_thread, log
from ui.alert import AlertDialogBuilder
from ui.bulletin import BulletinHelper
from org.telegram.tgnet import TLRPC
from org.telegram.messenger import NotificationCenter
from android.widget import Toast
from org.telegram.ui.ActionBar import Theme

from .utils import (
    java_len, make_runnable, make_click_listener,
    ChatUtils, MessageBuilder, InputMediaBuilder,
    SequentialWorker, NotificationListener, UpdateChecker,
    DialogBuilder
)
from .storage import StoredModel
from .settings import SettingsDataclass, SF


class EasyPlugin(BasePlugin):
    def __init__(self):
        super().__init__()
        self._workers: List[SequentialWorker] = []
        self._listeners: List[NotificationListener] = []

    # --- Отправка сообщений ---

    def send_text(self, chat_id: int, text: str, reply_to: int = 0,
                  entities: Any = None, silent: bool = False) -> None:
        try:
            req = TLRPC.TL_messages_sendMessage()
            req.peer = ChatUtils.get_input_peer(chat_id)
            req.message = text
            req.random_id = random.getrandbits(63)
            if silent:
                req.flags |= 128
            if reply_to > 0:
                req.reply_to = TLRPC.TL_inputReplyToMessage()
                req.reply_to.reply_to_msg_id = reply_to
                req.flags |= 1
            if entities and not entities.isEmpty():
                req.entities = entities
                req.flags |= 8
            send_request(req, RequestCallback(lambda r, e: None))
        except Exception:
            log(f"[{self.__class__.__name__}] send_text: {traceback.format_exc()}")

    def send_media(self, chat_id: int, input_media: Any, caption: str = "",
                   reply_to: int = 0, entities: Any = None) -> None:
        try:
            req = TLRPC.TL_messages_sendMedia()
            req.peer = ChatUtils.get_input_peer(chat_id)
            req.media = input_media
            req.message = caption
            req.random_id = random.getrandbits(63)
            if reply_to > 0:
                req.reply_to = TLRPC.TL_inputReplyToMessage()
                req.reply_to.reply_to_msg_id = reply_to
                req.flags |= 1
            if entities and not entities.isEmpty():
                req.entities = entities
                req.flags |= 8
            send_request(req, RequestCallback(lambda r, e: None))
        except Exception:
            log(f"[{self.__class__.__name__}] send_media: {traceback.format_exc()}")

    def forward_message(self, msg_obj: Any, to_chat_id: int, drop_author: bool = True) -> None:
        try:
            req = TLRPC.TL_messages_forwardMessages()
            req.from_peer = ChatUtils.get_input_peer(msg_obj.messageOwner.peer_id)
            req.to_peer = ChatUtils.get_input_peer(to_chat_id)
            req.id = ArrayList()
            req.id.add(msg_obj.messageOwner.id)
            req.random_id = ArrayList()
            req.random_id.add(random.getrandbits(63))
            req.drop_author = drop_author
            req.flags |= 8 if drop_author else 0
            send_request(req, RequestCallback(lambda r, e: None))
        except Exception:
            log(f"[{self.__class__.__name__}] forward_message: {traceback.format_exc()}")

    def delete_message(self, chat_id: int, message_id: int) -> None:
        try:
            id_list = ArrayList()
            id_list.add(message_id)
            channel_id = 0
            if str(chat_id).startswith("-100"):
                channel_id = int(str(chat_id)[4:])
            get_messages_controller().deleteMessages(
                id_list, None, None, chat_id, 0, True, channel_id
            )
        except Exception:
            log(f"[{self.__class__.__name__}] delete_message: {traceback.format_exc()}")

    # --- UI ---

    def show_toast(self, message: str) -> None:
        act = self._get_activity()
        if act:
            run_on_ui_thread(lambda: Toast.makeText(act, message, Toast.LENGTH_SHORT).show())

    def show_bulletin_info(self, message: str) -> None:
        BulletinHelper.show_info(message, get_last_fragment())

    def show_bulletin_error(self, message: str) -> None:
        BulletinHelper.show_error(message, get_last_fragment())

    def show_dialog(self, title: str, message: str = "",
                    positive_text: str = "OK", positive_callback: Callable = None,
                    negative_text: str = None, negative_callback: Callable = None) -> None:
        act = self._get_activity()
        if not act:
            return
        builder = AlertDialogBuilder(act)
        builder.set_title(title)
        if message:
            builder.set_message(message)
        if positive_text:
            builder.set_positive_button(
                positive_text, lambda b, w: positive_callback() if positive_callback else None
            )
        if negative_text:
            builder.set_negative_button(
                negative_text, lambda b, w: negative_callback() if negative_callback else None
            )
        run_on_ui_thread(builder.show)

    # --- Меню ---

    def add_chat_menu(self, text: str, on_click: Callable, icon: str = "msg_forward") -> None:
        self.add_menu_item(
            MenuItemData(
                menu_type=MenuItemType.CHAT_ACTION_MENU,
                text=text,
                on_click=on_click,
                icon=icon,
            )
        )

    def add_drawer_menu(self, text: str, on_click: Callable, icon: str = "msg_settings") -> None:
        self.add_menu_item(
            MenuItemData(
                menu_type=MenuItemType.DRAWER_MENU,
                text=text,
                on_click=on_click,
                icon=icon,
            )
        )

    # --- Нотификации ---

    def listen_notification(self, notification_id: int, callback: Callable) -> NotificationListener:
        listener = NotificationListener(callback, notification_id)
        account = get_account_instance()
        if account:
            account.getNotificationCenter().addObserver(listener, notification_id)
        self._listeners.append(listener)
        return listener

    def unlisten_notification(self, listener: NotificationListener) -> None:
        account = get_account_instance()
        if account:
            account.getNotificationCenter().removeObserver(listener, listener.notification_id)
        if listener in self._listeners:
            self._listeners.remove(listener)

    # --- Воркеры ---

    def create_worker(self, delay: float = 0.0) -> SequentialWorker:
        worker = SequentialWorker(delay=delay)
        worker.start()
        self._workers.append(worker)
        return worker

    # --- Типизированные настройки ---

    @property
    def my_id(self) -> int:
        return get_user_config().getClientUserId()

    def get_int(self, key: str, default: int = 0) -> int:
        return int(self.get_setting(key, str(default)))

    def get_float(self, key: str, default: float = 0.0) -> float:
        return float(self.get_setting(key, str(default)))

    def get_bool(self, key: str, default: bool = False) -> bool:
        return self.get_setting(key, str(default).lower()).lower() in ("true", "1", "yes", "on")

    def get_json(self, key: str, default: Any = None) -> Any:
        import json
        try:
            return json.loads(self.get_setting(key, "{}"))
        except Exception:
            return default if default is not None else {}

    def set_json(self, key: str, value: Any) -> None:
        import json
        self.set_setting(key, json.dumps(value))

    # --- Внутреннее ---

    def _get_activity(self):
        f = get_last_fragment()
        return f.getParentActivity() if f else None

    def on_plugin_unload(self):
        for worker in self._workers:
            worker.stop()
        self._workers.clear()
        for listener in list(self._listeners):
            self.unlisten_notification(listener)
        super().on_plugin_unload()