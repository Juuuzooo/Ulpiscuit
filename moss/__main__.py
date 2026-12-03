import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from .errors import ConflictError
from . import maintenance
from .models import ChatModel, OfflineModel
from .dsh import DshModel
from .persona import initialize_persona, read_persona
from .service import Conversation
from .storage import AREAS, Store
from .web import make_server


def inspect_workspace(store, area, event_id, turn_id=None):
    if turn_id is not None:
        basis = store.turn_basis(turn_id)
        if basis is None:
            raise ValueError("工作区中没有该轮已发布的判断记录。")
        return {"workspace": store.name, "request_id": turn_id, "basis": basis}
    if event_id is not None:
        return {"workspace": store.name, "event_id": event_id, "notes": store.event_notes(event_id)}
    persona = read_persona(store)
    report = {"workspace": store.name, "persona_name": persona["name"]}
    if area:
        report.update(area=area, records=store.records(area))
        if area == "personality":
            report["persona"] = persona
    else:
        latest, pending = store.snapshot()
        report.update(latest=latest, pending=pending, operations=store.operations(),
                      maintenance_operations=store.maintenance_operations(), maintenance_changes=store.maintenance_changes(),
                      handoffs=store.handoffs(), events=store.events(),
                      midterm=store.midterm(), proposals=store.proposals())
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="乌尔饼干 Ulpiscuit 本地记忆工作区")
    commands = parser.add_subparsers(dest="command", required=True)
    initialize = commands.add_parser("init", help="初始化工作区文件夹")
    initialize.add_argument("--workspace", type=Path, required=True)
    initialize.add_argument("--persona-name", help="首次建立 PERSONA.md 时使用的人格名称，默认为文件夹名")
    serve = commands.add_parser("serve", help="创建或重新打开工作区，启动网页")
    serve.add_argument("--workspace", type=Path, required=True, help="工作区文件夹")
    serve.add_argument("--port", type=int, default=8765, help="本机端口，0 表示自动分配")
    serve.add_argument("--model", choices=("offline", "dsh", "api"), default="offline",
                       help="offline 使用本地测试替身；dsh 通过 DeepSeek Harness；api 使用原有直连接口")
    inspect = commands.add_parser("inspect", help="读取已有工作区的状态及操作记录")
    inspect.add_argument("--workspace", type=Path, required=True)
    selection = inspect.add_mutually_exclusive_group()
    selection.add_argument("--area", choices=AREAS, help="检查指定区域中的有效记录与来源")
    selection.add_argument("--event", metavar="事件ID", help="沿指定事件的索引读取笔记原值与来源")
    selection.add_argument("--turn", metavar="轮次ID", help="检查已发布轮次选择的事件、有效笔记和行为规则版本")
    forget = commands.add_parser("forget", help="预览删除指定事件的影响范围，使用该次预览的确认码执行")
    forget.add_argument("--workspace", type=Path, required=True)
    forget.add_argument("--event", required=True)
    forget.add_argument("--confirm", metavar="确认码")
    maintain = commands.add_parser("maintain", help="按显式提供的工作区策略运行周期维护")
    maintain.add_argument("--workspace", type=Path, required=True)
    maintain.add_argument("--policy", type=Path, required=True, help="UTF-8 JSON 策略文件")
    maintain.add_argument("--origin", required=True, type=datetime.fromisoformat, help="策略起算时间（含时区）")
    maintain.add_argument("--as-of", required=True, type=datetime.fromisoformat, help="评估截止时间（含时区）")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            store = Store(args.workspace)
            persona_name = initialize_persona(store, args.persona_name)
            print(f"工作区已就绪：{store.path.parent}\n人格：{persona_name}")
            return 0
        if args.command in ("inspect", "forget", "maintain"):
            if not (args.workspace / "moss.sqlite3").is_file():
                parser.exit(1, "该文件夹中没有乌尔饼干工作区。\n")
            store = Store(args.workspace)
            if args.command == "inspect":
                report = inspect_workspace(store, args.area, args.event, args.turn)
            elif args.command == "forget":
                report = store.forget_event(args.event, confirmation=args.confirm)
            else:
                policy = json.loads(args.policy.read_text(encoding="utf-8-sig"))
                report = maintenance.run(store, origin=args.origin, as_of=args.as_of, policy=policy)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        if not 0 <= args.port <= 65535:
            parser.error("端口范围为 0 至 65535。")
        model = {"offline": OfflineModel, "dsh": DshModel.from_env, "api": ChatModel.from_env}[args.model]()
        store = Store(args.workspace)
        service = Conversation(store, model, persona_name=initialize_persona(store))
        with make_server("127.0.0.1", args.port, service) as server:
            print(f"工作区 {store.name} | 人格 {service.persona_name} | {model.label} | http://127.0.0.1:{server.server_port}/",
                  flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        return 0
    except (ValueError, OSError, sqlite3.Error, ConflictError) as exc:
        print(f"启动或读取工作区失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
