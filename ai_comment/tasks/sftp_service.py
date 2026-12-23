# -*- coding: utf-8 -*-
"""SFTP 取数与回传：两次回传分别由阶段一、阶段二完成时触发。"""

from __future__ import annotations

import asyncio
import gc
import logging
import os
import traceback
from datetime import datetime

import paramiko

logger = logging.getLogger(__name__)


async def sftp_get(config):
    """每天固定时间激活，并尝试拉取远端文件。"""
    await asyncio.sleep(3)
    trigger_time = config["trigger_time"]
    interval_seconds = config["INTERVAL_SECONDS"]
    retry_times = config["RETRY_TIMES"]
    INPUT_PREFIX = config["INPUT_PREFIX"]
    REMOTE_INPUT_DIR = config["REMOTE_INPUT_DIR"]
    LOCAL_INPUT_DIR = config["LOCAL_INPUT_DIR"]
    FILE_MAIN_SUFFIX = config['FILE_MAIN_SUFFIX']

    file_inner_time_str = f"{trigger_time.year}{trigger_time.month:02d}{trigger_time.day:02d}000000"
    file_full_name = f"{INPUT_PREFIX}{file_inner_time_str}.{FILE_MAIN_SUFFIX}"
    remote_avl_path = os.path.join(REMOTE_INPUT_DIR, file_full_name)
    local_avl_path = os.path.join(LOCAL_INPUT_DIR, file_full_name)
    while retry_times > 0:
        # 计算阻塞时间, 比如一直没拉取到9号的文件，那么到10号0点会自动进入阻塞
        now = datetime.now()
        if now < trigger_time:
            wait_seconds = (trigger_time - now).total_seconds()
            logger.info("早于 %s, sftp_get 将休眠 %.0f 秒",
                        trigger_time.strftime('%Y-%m-%d %H:%M:%S'), wait_seconds)
            await asyncio.sleep(wait_seconds)

        logger.info("sftp_get 任务激活中...")

        # 如果本地不存在待处理文件，或待处理文件为空文件
        if not os.path.exists(local_avl_path) or os.path.getsize(local_avl_path) == 0:
            logger.info("待处理文件未存在本地，尝试从远端拉取，远端路径: %s", remote_avl_path)
            try:
                ssh = paramiko.SSHClient()
                ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                ssh.connect(config['SFTP_HOSTNAME'],
                            config['SFTP_PORT'],
                            config['SFTP_USERNAME'],
                            config['SFTP_PASSWORD'])
                sftp = ssh.open_sftp()
                sftp.stat(remote_avl_path)  # 远端文件不存在时 raise IOError
                sftp.get(remote_avl_path, local_avl_path)
            except IOError as io_error:
                logger.error("连接失败或远端目标文件不存在 %s", io_error)
            except Exception as e:
                logger.error("SFTP 拉取异常: %s\n%s", e, traceback.format_exc())
            finally:
                if 'sftp' in locals():
                    sftp.close()
                if 'ssh' in locals():
                    ssh.close()

        if not os.path.exists(local_avl_path) or os.path.getsize(local_avl_path) == 0:
            logger.warning("文件拉取失败，等待 %s 秒后重试...", interval_seconds)
            await asyncio.sleep(interval_seconds)
            retry_times -= 1
            continue

        logger.info("现本地存在待处理文件，本地路径: %s", local_avl_path)
        break


async def sftp_put(config):
    try:
        trigger_time = config["trigger_time"]
        OUTPUT_PREFIX_CSV = config["OUTPUT_PREFIX_CSV"]
        LOCAL_OUTPUT_DIR = config["LOCAL_OUTPUT_DIR"]
        REMOTE_OUTPUT_DIR = config["REMOTE_OUTPUT_DIR"]
        file_inner_time_str = f"{trigger_time.year}{trigger_time.month:02d}{trigger_time.day:02d}000000"

        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(config['SFTP_HOSTNAME'],
                    config['SFTP_PORT'],
                    config['SFTP_USERNAME'],
                    config['SFTP_PASSWORD'])
        sftp = ssh.open_sftp()
        local_csv_output_path = os.path.join(LOCAL_OUTPUT_DIR, f"{OUTPUT_PREFIX_CSV}{file_inner_time_str}.csv")
        remote_csv_output_path = os.path.join(REMOTE_OUTPUT_DIR, f"{OUTPUT_PREFIX_CSV}{file_inner_time_str}.csv")

        if os.path.exists(local_csv_output_path):
            sftp.put(local_csv_output_path, remote_csv_output_path)
            logger.info("传输 %s 完成", local_csv_output_path)

    except Exception as e:
        logger.error("SFTP 回传异常: %s\n%s", e, traceback.format_exc())
    finally:
        if 'sftp' in locals():
            sftp.close()
        if 'ssh' in locals():
            ssh.close()
        gc.collect()
