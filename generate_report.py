
import subprocess
from collections import defaultdict
import datetime
import io
import os
import sys
import html
import matplotlib.pyplot as plt

from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table,
    TableStyle, Image, KeepTogether
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle


# =============================================================
# CONFIGURATION
# =============================================================

COLLEGE_NAME = (
    "Swami Keshvanand Institute of Technology,"
    " Management & Gramothan, Jaipur"
)

DEPARTMENT_NAME = "Department of Computer Science & Engineering"


# =============================================================
# 1. REPOSITORY INFORMATION
# =============================================================

def get_repo_info():
    """Get repository name and current branch."""

    repo_name = "Project-Repository"
    branch_name = "main"

    try:
        root_path = subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"],
            encoding="utf-8"
        ).strip()

        repo_name = os.path.basename(root_path)

    except Exception:
        try:
            remote_url = subprocess.check_output(
                ["git", "config", "--get", "remote.origin.url"],
                encoding="utf-8"
            ).strip()

            repo_name = (
                remote_url.rstrip("/")
                .split("/")[-1]
                .replace(".git", "")
            )

        except Exception:
            repo_name = os.path.basename(os.getcwd())

    try:
        branch_name = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            encoding="utf-8"
        ).strip()

    except Exception:
        pass

    return repo_name, branch_name


# =============================================================
# 2. GIT METRICS
# =============================================================

def get_git_metrics(interval="weekly", month=None):
    """
    Extract Git contribution statistics.

    Supported:
        weekly  : Last 7 days
        monthly : Last 30 days
        final   : Complete project history
        month   : Specific calendar month (YYYY-MM)
    """

    today = datetime.date.today()

    git_args = [
        "git",
        "log",
        "--no-merges",
        "--pretty=format:COMMIT|||%h|||%an|||%ad|||%s",
        "--date=short",
        "--numstat"
    ]

    # ---------------------------------------------------------
    # Date filtering
    # ---------------------------------------------------------

    if interval == "weekly":

        since_date = today - datetime.timedelta(days=7)

        git_args.append(
            f"--since={since_date.isoformat()} 00:00:00"
        )

        scope_title = f"Last 7 Days (Since {since_date})"

    elif interval == "monthly":

        since_date = today - datetime.timedelta(days=30)

        git_args.append(
            f"--since={since_date.isoformat()} 00:00:00"
        )

        scope_title = f"Last 30 Days (Since {since_date})"

    elif interval == "month":

        if not month:
            raise ValueError("Please provide month in YYYY-MM format.")

        try:
            start_date = datetime.datetime.strptime(
                month, "%Y-%m"
            ).date()

        except ValueError:
            raise ValueError(
                "Invalid month format. Use YYYY-MM, e.g. 2026-11."
            )

        if start_date.strftime("%Y-%m") != month:
            raise ValueError("Invalid month. Use YYYY-MM format.")

        # First day of the following month
        if start_date.month == 12:
            end_date = datetime.date(
                start_date.year + 1, 1, 1
            )
        else:
            end_date = datetime.date(
                start_date.year, start_date.month + 1, 1
            )

        git_args.append(
            f"--since={start_date.isoformat()} 00:00:00"
        )

        git_args.append(
            f"--until={end_date.isoformat()} 00:00:00"
        )

        scope_title = (
            f"{start_date.strftime('%B %Y')} "
            f"({start_date.strftime('%d %b')} - "
            f"{(end_date - datetime.timedelta(days=1)).strftime('%d %b %Y')})"
        )

    else:

        scope_title = "Complete Project Lifecycle (All Commits)"

    # ---------------------------------------------------------
    # Execute Git command
    # ---------------------------------------------------------

    try:
        raw_output = subprocess.check_output(
            git_args,
            encoding="utf-8",
            errors="replace"
        )

    except subprocess.CalledProcessError:
        print(
            "[ERROR] Git command failed. "
            "Make sure you are inside a Git repository."
        )

        return None, None, None, scope_title

    # ---------------------------------------------------------
    # Initialize data structures
    # ---------------------------------------------------------

    students = defaultdict(
        lambda: {
            "commits": 0,
            "added": 0,
            "deleted": 0,
            "active_days": set()
        }
    )

    timeline_activity = defaultdict(
        lambda: defaultdict(int)
    )

    student_logs = defaultdict(list)

    current_author = None

    # ---------------------------------------------------------
    # Parse Git output
    # ---------------------------------------------------------

    for line in raw_output.splitlines():

        line = line.strip()

        if not line:
            continue

        # New commit
        if line.startswith("COMMIT|||"):

            parts = line.split("|||", 4)

            if len(parts) < 5:
                current_author = None
                continue

            sha = parts[1].strip()
            author = parts[2].strip()
            date_str = parts[3].strip()
            msg = parts[4].strip()

            # Ignore automated bots
            if (
                "bot" in author.lower()
                or "github-actions" in author.lower()
            ):
                current_author = None
                continue

            current_author = author

            # Update student statistics
            students[current_author]["commits"] += 1

            students[current_author]["active_days"].add(
                date_str
            )

            student_logs[current_author].append(
                (date_str, sha, msg)
            )

            # -------------------------------------------------
            # Timeline grouping
            # -------------------------------------------------

            try:
                dt = datetime.datetime.strptime(
                    date_str, "%Y-%m-%d"
                ).date()

                if interval == "weekly":
                    # Group by individual day
                    period_key = dt

                elif interval in ("monthly", "month"):
                    # Group by ISO week (Monday)
                    period_key = (
                        dt - datetime.timedelta(days=dt.weekday())
                    )

                else:
                    # Group by calendar month
                    period_key = dt.replace(day=1)

                timeline_activity[period_key][current_author] += 1

            except ValueError:
                pass

        # Lines added and deleted
        elif current_author:

            parts = line.split("\t", 2)

            if len(parts) >= 2:

                added = parts[0]
                deleted = parts[1]

                # Ignore binary files (- -)
                if added.isdigit() and deleted.isdigit():

                    students[current_author]["added"] += int(added)

                    students[current_author]["deleted"] += int(deleted)

    return students, timeline_activity, student_logs, scope_title


# =============================================================
# 3. GENERATE CHARTS
# =============================================================

def create_charts(students, timeline_activity, interval):

    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(11, 3.8)
    )

    authors = list(students.keys())

    # Sort actual dates chronologically
    periods = sorted(timeline_activity.keys())

    # ---------------------------------------------------------
    # Graph 1: Commit Timeline
    # ---------------------------------------------------------

    if periods and authors:

        for author in authors:

            counts = [
                timeline_activity[p].get(author, 0)
                for p in periods
            ]

            ax1.plot(
                range(len(periods)),
                counts,
                marker="o",
                linewidth=2,
                label=author
            )

        if interval == "weekly":

            labels = [
                p.strftime("%a (%b %d)")
                for p in periods
            ]

        elif interval in ("monthly", "month"):

            labels = [
                p.strftime("%d %b")
                for p in periods
            ]

        else:

            labels = [
                p.strftime("%b %Y")
                for p in periods
            ]

        ax1.set_xticks(range(len(periods)))
        ax1.set_xticklabels(labels)

        ax1.set_title(
            f"Commit Timeline ({interval.capitalize()})",
            fontsize=10,
            fontweight="bold"
        )

        ax1.set_ylabel("Commits")

        ax1.tick_params(axis="x", rotation=30)

        ax1.grid(
            True,
            linestyle="--",
            alpha=0.5
        )

        ax1.legend(fontsize=8)

    else:

        ax1.text(
            0.5, 0.5,
            "No commits found in this interval",
            ha="center",
            va="center"
        )

    # ---------------------------------------------------------
    # Graph 2: Net Lines of Code
    # ---------------------------------------------------------

    if authors:

        net_loc = [
            students[a]["added"] - students[a]["deleted"]
            for a in authors
        ]

        ax2.bar(
            authors,
            net_loc,
            color="#4E79A7",
            width=0.45
        )

        ax2.set_title(
            "Net Lines of Code Written",
            fontsize=10,
            fontweight="bold"
        )

        ax2.set_ylabel("LOC (Added - Deleted)")

        ax2.tick_params(axis="x", rotation=25)

        ax2.grid(
            axis="y",
            linestyle="--",
            alpha=0.5
        )

    else:

        ax2.text(
            0.5, 0.5,
            "No LOC changes recorded",
            ha="center",
            va="center"
        )

    plt.tight_layout()

    img_buffer = io.BytesIO()

    plt.savefig(
        img_buffer,
        format="png",
        dpi=200
    )

    plt.close()

    img_buffer.seek(0)

    return Image(
        img_buffer,
        width=500,
        height=170
    )


# =============================================================
# 4. GENERATE PDF REPORT
# =============================================================

def generate_pdf(interval="weekly", month=None):

    repo_name, branch_name = get_repo_info()

    students, timeline_activity, student_logs, scope_title = (
        get_git_metrics(interval, month)
    )

    if students is None:
        return

    date_stamp = datetime.date.today().strftime("%Y-%m-%d")

    # ---------------------------------------------------------
    # Report titles and filenames
    # ---------------------------------------------------------

    if interval == "weekly":

        report_title = "Weekly Progress Report (Form-3)"

        file_period = "Weekly"

    elif interval == "monthly":

        report_title = "Monthly Progress Report (Form-3)"

        file_period = "Monthly"

    elif interval == "month":

        month_date = datetime.datetime.strptime(
            month, "%Y-%m"
        )

        month_name = month_date.strftime("%B_%Y")

        report_title = (
            f"Monthly Progress Report (Form-3) - "
            f"{month_date.strftime('%B %Y')}"
        )

        file_period = month_name

    else:

        report_title = "Final Project Evaluation Report"

        file_period = "Final"

    doc_name = (
        f"{repo_name}_{file_period}_"
        f"Progress_Report_Form-3_{date_stamp}.pdf"
        if interval != "final"
        else f"{repo_name}_Final_Report_{date_stamp}.pdf"
    )

    # ---------------------------------------------------------
    # PDF document configuration
    # ---------------------------------------------------------

    doc = SimpleDocTemplate(
        doc_name,
        pagesize=letter,
        rightMargin=36,
        leftMargin=36,
        topMargin=30,
        bottomMargin=30
    )

    styles = getSampleStyleSheet()

    college_style = ParagraphStyle(
        "CollegeStyle",
        parent=styles["Heading1"],
        fontSize=13.5,
        leading=17,
        textColor=colors.HexColor("#0F172A"),
        alignment=1,
        spaceAfter=2
    )

    dept_style = ParagraphStyle(
        "DeptStyle",
        parent=styles["Normal"],
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#475569"),
        alignment=1,
        spaceAfter=6
    )

    title_style = ParagraphStyle(
        "TitleStyle",
        parent=styles["Heading2"],
        fontSize=13,
        leading=17,
        textColor=colors.HexColor("#1A365D"),
        alignment=1,
        spaceAfter=5
    )

    repo_style = ParagraphStyle(
        "RepoStyle",
        parent=styles["Normal"],
        fontSize=9.5,
        leading=14,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=3
    )

    meta_style = ParagraphStyle(
        "MetaStyle",
        parent=styles["Normal"],
        fontSize=8.5,
        textColor=colors.HexColor("#64748B"),
        spaceAfter=8
    )

    section_style = ParagraphStyle(
        "SectionStyle",
        parent=styles["Heading2"],
        fontSize=10.5,
        leading=14,
        textColor=colors.HexColor("#0F172A"),
        spaceBefore=7,
        spaceAfter=4
    )

    sub_section_style = ParagraphStyle(
        "SubSectionStyle",
        parent=styles["Heading3"],
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#2563EB"),
        spaceBefore=5,
        spaceAfter=2
    )

    msg_style = ParagraphStyle(
        "MsgStyle",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#1E293B")
    )

    meta_cell_style = ParagraphStyle(
        "MetaCellStyle",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#475569"),
        alignment=1
    )

    marks_style = ParagraphStyle(
        "MarksStyle",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#0F172A"),
        alignment=1
    )

    sig_block_style = ParagraphStyle(
        "SigBlockStyle",
        parent=styles["Normal"],
        fontSize=9,
        leading=15,
        textColor=colors.HexColor("#0F172A"),
        alignment=0
    )

    story = []

    # =========================================================
    # SECTION 1: COLLEGE HEADER
    # =========================================================

    story.append(
        Paragraph(
            f"<b>{html.escape(COLLEGE_NAME)}</b>",
            college_style
        )
    )

    story.append(
        Paragraph(
            f"<b>{html.escape(DEPARTMENT_NAME)}</b>",
            dept_style
        )
    )

    story.append(
        Paragraph(
            f"<u><b>{html.escape(report_title)}</b></u>",
            title_style
        )
    )

    story.append(Spacer(1, 3))

    # =========================================================
    # SECTION 2: REPOSITORY METADATA
    # =========================================================

    story.append(
        Paragraph(
            f"<b>Project Repository:</b> "
            f"<font color='#2563EB'><b>{html.escape(repo_name)}</b></font>"
            f" &nbsp;|&nbsp; "
            f"<b>Branch:</b> "
            f"<code>{html.escape(branch_name)}</code>",
            repo_style
        )
    )

    story.append(
        Paragraph(
            f"<b>Evaluation Window:</b> {html.escape(scope_title)}"
            f" &nbsp;|&nbsp; "
            f"<b>Generated On:</b> "
            f"{datetime.date.today().strftime('%B %d, %Y')}",
            meta_style
        )
    )

    # =========================================================
    # SECTION 3: INDIVIDUAL CONTRIBUTION TABLE
    # =========================================================

    story.append(
        Paragraph(
            "1. Individual Contribution Breakdown",
            section_style
        )
    )

    total_commits = sum(
        data["commits"]
        for data in students.values()
    )

    table_data = [[
        "Student Name",
        "Commits (%)",
        "Lines Added",
        "Lines Deleted",
        "Net LOC",
        "Active Days"
    ]]

    if students:

        for name, data in students.items():

            pct = (
                data["commits"] / total_commits * 100
                if total_commits > 0
                else 0
            )

            net = data["added"] - data["deleted"]

            table_data.append([
                Paragraph(html.escape(name), msg_style),
                f"{data['commits']} ({pct:.1f}%)",
                f"+{data['added']:,}",
                f"-{data['deleted']:,}",
                f"{net:,}",
                f"{len(data['active_days'])} days"
            ])

    else:

        table_data.append([
            "No commits found in this period.",
            "-", "-", "-", "-", "-"
        ])

    table = Table(
        table_data,
        colWidths=[120, 80, 80, 80, 80, 100]
    )

    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0),
         colors.HexColor("#1E293B")),

        ("TEXTCOLOR", (0, 0), (-1, 0),
         colors.whitesmoke),

        ("ALIGN", (0, 0), (-1, -1), "CENTER"),

        ("ALIGN", (0, 1), (0, -1), "LEFT"),

        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),

        ("FONTSIZE", (0, 0), (-1, -1), 8),

        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),

        ("TOPPADDING", (0, 0), (-1, -1), 3.5),

        ("GRID", (0, 0), (-1, -1),
         0.5, colors.HexColor("#CBD5E1")),

        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
         [colors.white, colors.HexColor("#F8FAFC")]),
    ]))

    story.append(table)

    story.append(Spacer(1, 6))

    # =========================================================
    # SECTION 4: VISUAL CHARTS
    # =========================================================

    story.append(
        Paragraph(
            "2. Visual Trends & Volume",
            section_style
        )
    )

    chart_image = create_charts(
        students,
        timeline_activity,
        interval
    )

    story.append(chart_image)

    story.append(Spacer(1, 6))

    # =========================================================
    # SECTION 5: DETAILED COMMIT LOGS
    # =========================================================

    story.append(
        Paragraph(
            f"3. Detailed Commit Logs & Mentor Evaluation "
            f"({interval.capitalize()})",
            section_style
        )
    )

    if not student_logs:

        story.append(
            Paragraph(
                "<i>No commit logs found for this timeframe.</i>",
                styles["Normal"]
            )
        )

    else:

        for student_name, logs in student_logs.items():

            student_section = []

            student_section.append(
                Paragraph(
                    f"<b>Student:</b> "
                    f"{html.escape(student_name)} "
                    f"— <i>{len(logs)} commit(s)</i>",
                    sub_section_style
                )
            )

            log_table_data = [[
                "Date",
                "Hash",
                "Commit Message",
                "Mentor Marks (/10)"
            ]]

            # First commit row contains mentor marks
            first_date, first_sha, first_msg = logs[0]

            safe_msg = (
                html.escape(first_msg)
                if first_msg
                else "(No commit message)"
            )

            log_table_data.append([
                Paragraph(first_date, meta_cell_style),

                Paragraph(
                    f"<code>{html.escape(first_sha)}</code>",
                    meta_cell_style
                ),

                Paragraph(safe_msg, msg_style),

                Paragraph("<b>_____ / 10</b>", marks_style)
            ])

            # Remaining commit rows
            for date_val, sha_val, msg_val in logs[1:]:

                safe_msg = (
                    html.escape(msg_val)
                    if msg_val
                    else "(No commit message)"
                )

                log_table_data.append([
                    Paragraph(date_val, meta_cell_style),

                    Paragraph(
                        f"<code>{html.escape(sha_val)}</code>",
                        meta_cell_style
                    ),

                    Paragraph(safe_msg, msg_style),

                    ""
                ])

            num_rows = len(log_table_data)

            log_table = Table(
                log_table_data,
                colWidths=[65, 50, 335, 90],
                repeatRows=1
            )

            t_style = [
                ("BACKGROUND", (0, 0), (-1, 0),
                 colors.HexColor("#475569")),

                ("TEXTCOLOR", (0, 0), (-1, 0),
                 colors.whitesmoke),

                ("ALIGN", (0, 0), (-1, -1), "LEFT"),

                ("ALIGN", (3, 0), (3, -1), "CENTER"),

                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),

                ("FONTSIZE", (0, 0), (-1, -1), 7.5),

                ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),

                ("TOPPADDING", (0, 0), (-1, -1), 2.5),

                ("GRID", (0, 0), (-1, -1),
                 0.5, colors.HexColor("#CBD5E1")),

                ("ROWBACKGROUNDS", (0, 1), (2, -1),
                 [colors.white, colors.HexColor("#F8FAFC")]),

                ("BACKGROUND", (3, 1), (3, num_rows - 1),
                 colors.HexColor("#FEF3C7")),

                ("VALIGN", (3, 1), (3, num_rows - 1), "MIDDLE")
            ]

            # Merge mentor marks only when multiple rows exist
            if num_rows > 2:

                t_style.append(
                    ("SPAN", (3, 1), (3, num_rows - 1))
                )

            log_table.setStyle(
                TableStyle(t_style)
            )

            student_section.append(log_table)

            student_section.append(Spacer(1, 5))

            story.append(
                KeepTogether(student_section)
            )

    # =========================================================
    # SECTION 6: SIGNATURES
    # =========================================================

    story.append(Spacer(1, 16))

    mentor_cell = [
        Paragraph(
            "<b>Name:</b> ___________________________",
            sig_block_style
        ),

        Paragraph(
            "<b>Designation:</b> Project Mentor",
            sig_block_style
        ),

        Spacer(1, 6),

        Paragraph(
            "<b>Signature:</b> ________________________",
            sig_block_style
        )
    ]

    coordinator_cell = [
        Paragraph(
            "<b>Name:</b> ___________________________",
            sig_block_style
        ),

        Paragraph(
            "<b>Designation:</b> Lab Coordinator",
            sig_block_style
        ),

        Spacer(1, 6),

        Paragraph(
            "<b>Signature:</b> ________________________",
            sig_block_style
        )
    ]

    sig_table = Table(
        [[mentor_cell, coordinator_cell]],
        colWidths=[270, 270]
    )

    sig_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),

        ("LEFTPADDING", (0, 0), (0, -1), 0),

        ("LEFTPADDING", (1, 0), (1, -1), 40),

        ("RIGHTPADDING", (0, 0), (-1, -1), 0),

        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),

        ("TOPPADDING", (0, 0), (-1, -1), 0),
    ]))

    story.append(
        KeepTogether(sig_table)
    )

    # =========================================================
    # BUILD PDF
    # =========================================================

    doc.build(story)

    print("\n[SUCCESS] PDF Generated Successfully!")

    print(f"File: {doc_name}")

    print(f"Students Found: {len(students)}")

    print(f"Total Commits: {total_commits}")

    print(f"Evaluation Period: {scope_title}")


# =============================================================
# 5. MAIN PROGRAM
# =============================================================

if __name__ == "__main__":

    args = sys.argv[1:]

    try:

        if not args:

            # Default: Weekly report
            generate_pdf("weekly")

        elif args[0].lower() == "weekly":

            generate_pdf("weekly")

        elif args[0].lower() == "monthly":

            generate_pdf("monthly")

        elif args[0].lower() == "final":

            generate_pdf("final")

        elif args[0].lower() == "month":

            if len(args) < 2:

                print(
                    "Usage: python report.py month YYYY-MM"
                )

                sys.exit(1)

            generate_pdf(
                interval="month",
                month=args[1]
            )

        else:

            print("\nInvalid option.")

            print("\nAvailable commands:")

            print("python report.py")
            print("python report.py weekly")
            print("python report.py monthly")
            print("python report.py month 2026-11")
            print("python report.py month 2026-10")
            print("python report.py final")

    except ValueError as e:

        print(f"\n[ERROR] {e}")

    except Exception as e:

        print(f"\n[ERROR] Report generation failed: {e}")
