class GenerationCancelled(Exception):

    """生成処理がユーザーにキャンセルされたことを示す例外"""


def check_cancel(cancel_event):

    if cancel_event is not None and cancel_event.is_set():

        raise GenerationCancelled()


def start_task(name, total=None):

    print()

    if total is None:

        print(f"=== {name} 開始 ===")

    else:

        print(
            f"=== {name} 開始 "
            f"(対象 {total}件) ==="
        )


def update_progress(
        current,
        total,
        step=10):

    if current % step == 0:

        pct = (
            current / total
        ) * 100

        print(
            f"[{current}/{total}] "
            f"{pct:.1f}%",
            flush=True
        )

    else:

        print(
            ".",
            end="",
            flush=True
        )


def end_task(name):

    print()
    print(f"=== {name} 完了 ===")